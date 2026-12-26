"""Tests for the session view's carry: the next session of a seat writes on in one app."""
import hashlib
import json
import os
import re
import stat
import time
import tomllib
import zipfile

import pytest

from sessionphone import viewlock
from sessionphone.view import follower

TS = "2026-12-20T12:00:00.000Z"
FPR = "DF15CC7719160638C3E234B4D9618EDFE52E06EE"
OTHER = "0123456789ABCDEF0123456789ABCDEF01234567"
OWNER = f"owner  luke@example.net  key:{FPR}\n"
REPINNED = OWNER.replace(FPR, OTHER)


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    for name, key in (("home", "HOME"), ("tmp", "TMPDIR")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(key, str(tmp_path / name))


def human(text):
    return {"type": "user", "timestamp": TS, "origin": {"kind": "human"},
            "message": {"role": "user", "content": text}}


def step(desc):
    return {"type": "assistant", "timestamp": TS, "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "true", "description": desc}}]}}


def append(log, *records):
    with open(log, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r) + "\n" for r in records))


def channels(tmp_path, text=OWNER):
    p = tmp_path / "channels.txt"
    p.write_text(text, encoding="utf-8")
    p.chmod(0o600)
    return str(p)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Sender:
    """The bot, for every session of a test: each app it is sent is a new message."""

    def __init__(self):
        self.files, self.updates, self.feeds, self.tried = [], [], [], []
        self.fail = []          # what the next updates raise, None for one that goes
        self.view = None
        self.held = []          # (on, the view's path, whether it is locked) at each feed call

    def send_file(self, channel, path, text):
        with zipfile.ZipFile(path) as z:
            name = tomllib.loads(z.read("manifest.toml").decode())["name"]
        self.files.append((channel, name, text))
        return 12, 900 + len(self.files)

    def update(self, msg_id, payload, summary_line):
        self.tried.append((msg_id, payload["seq"]))
        error = self.fail.pop(0) if self.fail else None
        if error:
            raise error
        self.updates.append((msg_id, json.loads(json.dumps(payload))))

    def realtime(self, msg_id, payload):
        return True

    def feed(self, msg_id, on):
        self.feeds.append((msg_id, on))
        self.held.append((on, self.view, self.view is not None and viewlock.held(self.view)))


REFUSED = "dc-xdc-update exit 3: REFUSED"
NEW_APP = "the first update was refused: a new app"


class Seat:
    """One seat's sessions, each `app view --follow` whole, over one bot."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch, self.sender, self.dir = tmp_path, monkeypatch, Sender(), tmp_path / "carry"
        real = follower.Carry
        monkeypatch.setattr(follower, "Carry", lambda path: real(path, wait=0.1))
        monkeypatch.setattr(follower, "DcSender", lambda: self.sender)
        monkeypatch.setattr(follower.signal, "signal", lambda *_: None)
        monkeypatch.setattr(follower.Follower, "POLL", 0)
        # a clock that stands at 0: the seqs are a plain count, 1, 2, 3
        monkeypatch.setattr(follower.Follower.__init__, "__defaults__", tuple(
            (lambda: 0.0) if d is time.time else d for d in follower.Follower.__init__.__defaults__))

    def session(self, sid, *records, extra=(), listing=OWNER, alive=lambda pid: False, carry=True):
        """Runs SID (again, on its own state, when it ran before) for one pass
        and its end. -> its exit; its log is self.log(sid)."""
        self.patch.setattr(follower, "alive", alive)
        log = self.tmp / f"{sid}.jsonl"
        if not log.exists():
            append(log, human("launcher"))
        append(log, *records)
        return follower.main([str(log), "--follow", "--state", str(self.tmp / sid), "--channel", "owner",
                              "--pid", "1", "--channels-file", channels(self.tmp, listing), "--title", f"Pat {sid}",
                              *(("--carry", str(self.dir), "--name", "Pat") if carry else ()), *extra])

    def log(self, sid):
        return (self.tmp / sid / "follower.log").read_text(encoding="utf-8")

    def state(self, sid):
        return json.loads((self.tmp / sid / "state.json").read_text())

    def carry(self):
        return json.loads((self.dir / "carry.json").read_text())

    def edit(self, **fields):
        (self.dir / "carry.json").write_text(json.dumps({**self.carry(), **fields}))

    def seqs(self):
        return [(m, p["seq"]) for m, p in self.sender.updates]


@pytest.fixture
def seat(tmp_path, monkeypatch):
    return Seat(tmp_path, monkeypatch)


def kinds(payload):
    return [e["type"] for e in payload["events"]]


def labels(payload):
    return [e["label"] for e in payload["events"] if e["type"] == "step"]


# ---- one session after another -------------------------------------------------

def test_the_next_session_writes_on_in_the_same_app(seat):
    assert seat.session("s1", step("one")) == 0
    assert seat.session("s2", step("two")) == 0
    assert seat.sender.files == [("owner", "Session view: Pat", "Session view: Pat. Live while I work.")]
    assert seat.seqs() == [(901, 1), (901, 2)]
    first, second = [p for _m, p in seat.sender.updates]
    for payload, title, label in ((first, "Pat s1", "one"), (second, "Pat s2", "two")):
        assert kinds(payload) == ["session", "step"] and labels(payload) == [label]
        event = payload["events"][0]
        assert set(event) == {"type", "title", "at"} and event["title"] == payload["title"] == title
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", event["at"])
    assert "a new app: no carry\n" in seat.log("s1") and "carried on: msg 901, seq 1\n" in seat.log("s2")
    assert seat.carry() == {"v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 901, "seq": 2,
                            "page": follower.page_sum(), "updates": 2, "counts": {}, "sent_at": 0}
    assert seat.state("s2")["offset"] == os.path.getsize(seat.tmp / "s2.jsonl")
    assert "offset" not in seat.carry()


def test_a_session_started_again_says_its_start_once(seat):
    seat.session("s1", step("one"))
    seat.session("s2", step("two"))
    seat.session("s1", step("three"))       # its own offset, the seat's seq
    assert seat.seqs() == [(901, 1), (901, 2), (901, 3)]
    last = seat.sender.updates[-1][1]
    assert kinds(last) == ["step"] and labels(last) == ["three"]


def test_only_the_first_batch_begins_with_the_session(seat):
    seat.patch.setattr(follower.Follower, "MAX_BYTES", 1)
    seat.session("s1", step("one"), step("two"))
    assert [kinds(p) for _m, p in seat.sender.updates] == [["session", "step"], ["step"]]


def test_a_session_that_shows_nothing_sends_nothing(seat):
    seat.session("s1", step("one"))
    assert seat.session("s2") == 0
    assert seat.seqs() == [(901, 1)] and len(seat.sender.files) == 1
    assert seat.carry()["seq"] == 1


def test_the_start_is_the_wall_clock_in_utc(tmp_path):
    fol = follower.Follower(str(tmp_path / "l"), str(tmp_path / "s"), Sender(), channels(tmp_path), "owner",
                            "Pat 13:00", clock=Clock(), wall=lambda: 86400.0 + 3661)
    assert fol.session_event() == {"type": "session", "title": "Pat 13:00", "at": "1970-01-02T01:01:01Z"}


def test_a_seq_spent_and_never_sent_is_not_used_again(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [KeyboardInterrupt()]        # the session ends here, its seq on disk
    with pytest.raises(KeyboardInterrupt):
        seat.session("s2", step("two"))
    assert seat.sender.tried[-1] == (901, 2) and seat.state("s2")["apps"] == {}
    seat.session("s3", step("three"))
    assert seat.seqs() == [(901, 1), (901, 3)]


# ---- two at once -----------------------------------------------------------------

def test_two_at_once_then_one_new_app_then_one_carried(seat):
    seat.session("s1", step("one"))
    lock = viewlock.take(seat.dir / viewlock.FILE)
    before = seat.carry()
    try:
        assert seat.session("s2", step("two")) == 0
    finally:
        lock.close()
    assert seat.sender.files[1:] == [("owner", "Session view: Pat s2", "Session view: Pat s2. Live while I work.")]
    assert "the seat's view is held by another session: an app of my own\n" in seat.log("s2")
    assert seat.seqs()[1:] == [(902, 1)] and kinds(seat.sender.updates[-1][1]) == ["step"]
    own = str(seat.tmp / "s2" / viewlock.FILE)
    assert seat.sender.held[-2:] == [(True, own, True), (False, own, True)]
    assert json.loads((seat.dir / "newer.json").read_text()) == {"v": 1, "msg_id": 902}
    assert seat.carry() == before
    seat.session("s3", step("three"))
    assert "a new app: a newer app\n" in seat.log("s3")
    assert not (seat.dir / "newer.json").exists() and seat.carry()["msg_id"] == 903
    seat.session("s4", step("four"))
    assert len(seat.sender.files) == 3 and seat.seqs()[2:] == [(903, 2), (903, 3)]


def test_a_session_that_lost_the_seat_leaves_its_app(seat):
    """It held the lock, ended, and another took the seat: its state must not
    lead it back into the app the other one writes in."""
    seat.session("s1", step("one"))
    lock = viewlock.take(seat.dir / viewlock.FILE)
    try:
        seat.session("s1", step("two"))
        seat.session("s1", step("three"))       # and its own app is kept
    finally:
        lock.close()
    assert seat.seqs() == [(901, 1), (902, 2), (902, 3), (902, 4)]      # the third says that it ended
    assert [labels(p) for _m, p in seat.sender.updates] == [["one"], ["one", "two"], [], ["three"]]


def test_a_session_started_again_without_a_carry_leaves_the_seats_app(seat):
    """Its state names the seat's app, and it holds no lock: a seq it spent there
    would be spent again by the next session, and the page drops that one."""
    seat.session("s1", step("one"))
    seat.session("s1", step("two"), carry=False)
    seat.session("s2", step("three"))
    assert seat.seqs() == [(901, 1), (902, 2), (902, 3), (901, 2)]      # the third says that it ended
    assert labels(seat.sender.updates[-1][1]) == ["three"]


def test_a_folder_that_cannot_be_made_leaves_the_view_its_own_app(seat):
    seat.dir.write_text("a file, not a folder")
    assert seat.session("s1", step("one")) == 0
    assert seat.seqs() == [(901, 1)] and "newer.json not written" in seat.log("s1")


# ---- why a new app ---------------------------------------------------------------

KEPT = {"v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 901, "seq": 7, "page": "p"}


@pytest.mark.parametrize("change,newer,new,why", [
    ({}, None, False, None),
    ({}, 900, False, None),
    ({}, 901, False, None),
    ({"seq": 4999}, None, False, None),
    (None, None, True, "asked for"),
    ({"key": OTHER}, 902, True, "asked for"),
    (None, 902, False, "no carry"),
    ({"msg_id": None, "key": OTHER}, None, False, "no carry"),
    ({"channel": "team"}, None, False, "another key"),
    ({"key": OTHER, "page": "q"}, None, False, "another key"),
    ({"page": "q", "seq": 5000}, None, False, "another page"),
    ({"seq": 5000}, 902, False, "full"),
    ({}, 902, False, "a newer app"),
])
def test_fresh_reason(change, newer, new, why):
    kept = {} if change is None else {**KEPT, **change}
    assert follower.fresh_reason(kept, "owner", FPR, "p", newer, new=new) == why


def test_page_sum_is_of_the_page_the_app_packs(tmp_path):
    with zipfile.ZipFile(follower.build_app(str(tmp_path / "a.xdc"), "Pat")) as z:
        assert follower.page_sum() == hashlib.sha256(z.read("index.html")).hexdigest()
    (tmp_path / "p.html").write_text("other")
    assert follower.page_sum(str(tmp_path / "p.html")) == hashlib.sha256(b"other").hexdigest()


@pytest.mark.parametrize("edit,listing,extra,why", [
    ({}, REPINNED, (), "another key"),
    ({"page": "0" * 64}, OWNER, (), "another page"),
    ({"updates": 5000}, OWNER, (), "full"),
    ({}, OWNER, ("--new",), "asked for"),
])
def test_a_start_that_needs_a_new_app(seat, edit, listing, extra, why):
    seat.session("s1", step("one"))
    seat.edit(**edit)
    assert seat.session("s2", step("two"), listing=listing, extra=extra) == 0
    assert f"a new app: {why}\n" in seat.log("s2")
    assert [f[1] for f in seat.sender.files] == ["Session view: Pat"] * 2
    assert seat.seqs() == [(901, 1), (902, 2)]
    kept = seat.carry()
    assert (kept["msg_id"], kept["seq"], kept["page"]) == (902, 2, follower.page_sum())
    assert kept["key"] == (OTHER if listing == REPINNED else FPR)


def test_a_session_started_again_can_ask_for_a_new_app(seat):
    """Its own state.json names the last app, and that is not the one it is bound to."""
    seat.session("s1", step("one"))
    seat.session("s1", step("two"), extra=("--new",))
    assert seat.seqs() == [(901, 1), (902, 2), (902, 3)]
    assert kinds(seat.sender.updates[1][1]) == ["session", "step", "step"]      # a new app says when it started
    assert seat.sender.updates[2][1]["events"] == [] and seat.sender.updates[2][1]["doing"]["now"] == "ended"


def test_a_line_with_no_key_sends_nothing(seat):
    seat.session("s1", step("one"))
    assert seat.session("s2", step("two"), listing="owner  chat:14\n") == 3
    assert len(seat.sender.files) == 1 and seat.seqs() == [(901, 1)]
    assert seat.carry()["msg_id"] == 901


def test_a_key_changed_mid_run_closes(seat):
    seat.session("s1", step("one"))
    asked = []

    def alive(_pid):
        asked.append(1)
        channels(seat.tmp, REPINNED)
        append(seat.tmp / "s2.jsonl", step("after the key changed"))
        return len(asked) < 8

    seat.patch.setattr(follower.Follower, "DOOR_S", 0)
    assert seat.session("s2", alive=alive) == 3
    assert len(asked) == 1
    assert len(seat.sender.files) == 1 and seat.sender.tried == [(901, 1)]


# ---- the first update refused ------------------------------------------------------

def test_a_first_update_refused_sends_one_new_app(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [follower.Refused(REFUSED)]
    assert seat.session("s2", step("two")) == 0
    assert NEW_APP in seat.log("s2")
    assert [f[1] for f in seat.sender.files] == ["Session view: Pat"] * 2
    assert seat.sender.tried == [(901, 1), (901, 2), (902, 3)]
    msg, payload = seat.sender.updates[-1]
    assert (msg, payload["seq"], kinds(payload), labels(payload)) == (902, 3, ["session", "step"], ["two"])
    # his live words move to the new app, and the old one's feed is let go
    assert seat.sender.feeds[2:] == [(901, True), (901, False), (902, True), (902, False)]
    seat.session("s3", step("three"))
    assert seat.seqs()[-1] == (902, 4)


def test_a_first_update_that_is_late_sends_no_new_app(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [follower.Late("dc-xdc-update gave no answer in 40 s")]
    assert seat.session("s2", step("two")) == 0
    assert len(seat.sender.files) == 1 and seat.sender.tried == [(901, 1), (901, 2)]
    assert seat.session("s3", step("three")) == 0
    assert len(seat.sender.files) == 1 and seat.sender.tried[2:] == [(901, 3)]


def test_the_new_app_of_a_session_started_again_says_its_start(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [follower.Refused(REFUSED)]
    assert seat.session("s1", step("two")) == 0
    msg, payload = seat.sender.updates[-1]
    assert (msg, payload["seq"], kinds(payload), labels(payload)) == (902, 3, ["session", "step", "step"], ["one", "two"])


def test_a_new_app_that_is_refused_is_not_sent_twice(seat):
    seat.sender.fail = [follower.Refused(REFUSED)] * 2
    assert seat.session("s1", step("one")) == 3
    assert len(seat.sender.files) == 1 and seat.sender.tried == [(901, 1)]
    assert NEW_APP not in seat.log("s1") and f"closed: {REFUSED}\n" in seat.log("s1")


def test_the_seq_of_the_second_try_is_spent_before_it_goes(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [follower.Refused(REFUSED), KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        seat.session("s2", step("two"))
    assert (seat.carry()["msg_id"], seat.carry()["seq"]) == (902, 3)


def test_a_second_refusal_closes(seat):
    seat.session("s1", step("one"))
    seat.sender.fail = [follower.Refused(REFUSED)] * 5
    assert seat.session("s2", step("two")) == 3
    assert len(seat.sender.files) == 2 and seat.sender.tried[1:] == [(901, 2), (902, 3)]
    assert f"closed: {REFUSED}\n" in seat.log("s2")


def test_a_refusal_after_a_confirmed_update_closes(seat):
    seat.patch.setattr(follower.Follower, "MAX_BYTES", 1)      # a record an update
    seat.sender.fail = [None, follower.Refused(REFUSED)]
    assert seat.session("s1", step("one"), step("two")) == 3
    assert len(seat.sender.files) == 1 and seat.sender.tried == [(901, 1), (901, 2)]
    assert NEW_APP not in seat.log("s1")


def test_a_closed_door_is_no_refusal(tmp_path):
    carry = follower.Carry(tmp_path / "carry")
    assert carry.take()
    log = tmp_path / "log.jsonl"
    append(log, human("launcher"), step("one"))
    sender, rebinds = Sender(), []
    fol = follower.Follower(str(log), str(tmp_path / "s"), sender, channels(tmp_path), "owner", "Pat 13:00",
                            clock=Clock(), carry=carry)
    fol.rebind = lambda: rebinds.append(1)
    fol.bind(follower.build_app(str(tmp_path / "a.xdc"), "Pat"), "the app")
    channels(tmp_path, REPINNED)
    fol.read()
    with pytest.raises(follower.DoorClosed):
        fol.flush()
    carry.release()
    assert rebinds == [] and sender.tried == []


# ---- the lock and the files -----------------------------------------------------------

def test_one_lock_for_the_seat_and_the_feed(seat):
    seat.session("s1", step("one"))
    path = str(seat.dir / viewlock.FILE)
    assert seat.sender.feeds == [(901, True), (901, False)]
    assert seat.sender.held == [(True, path, True), (False, path, True)]
    assert not viewlock.held(path)
    assert not (seat.tmp / "s1" / viewlock.FILE).exists()


def test_letting_the_words_go_keeps_the_carrys_lock(tmp_path):
    carry = follower.Carry(tmp_path / "carry")
    assert carry.take()
    fol = follower.Follower(str(tmp_path / "l"), str(tmp_path / "s"), Sender(), channels(tmp_path), "owner",
                            "Pat 13:00", clock=Clock(), carry=carry)
    fol.bind(follower.build_app(str(tmp_path / "a.xdc"), "Pat"), "the app")
    assert fol.words(True) and fol.words(False)
    assert viewlock.held(carry.lock_path)
    carry.release()
    carry.release()
    assert not viewlock.held(carry.lock_path)


def test_the_carrys_files(tmp_path):
    carry = follower.Carry(tmp_path / "carry", wait=0.1)
    with pytest.raises(RuntimeError):
        carry.write({"v": 1})
    assert carry.take()
    assert stat.S_IMODE(os.stat(tmp_path / "carry").st_mode) == 0o700
    assert carry.lock_path == str(tmp_path / "carry" / "view.lock")
    assert follower.Carry(tmp_path / "carry", wait=0.1).take() is False
    assert carry.read() == {} and carry.newer() is None
    carry.clear_newer()                                     # absent is fine
    carry.write(KEPT)
    assert carry.read() == KEPT
    kept = tmp_path / "carry" / "carry.json"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    for broken in ("{", "[1]", '{"v": 2, "msg_id": 1}'):
        kept.write_text(broken)
        assert carry.read() == {}
    follower.Carry(tmp_path / "carry").note_newer(905)      # by a session without the lock
    assert carry.newer() == 905
    for broken in ("{", '{"v": 1, "msg_id": "905"}'):
        (tmp_path / "carry" / "newer.json").write_text(broken)
        assert carry.newer() is None
    carry.clear_newer()
    assert sorted(os.listdir(tmp_path / "carry")) == ["carry.json", "view.lock"]
    carry.release()


def test_take_waits_as_long_as_it_is_told(tmp_path):
    lock = viewlock.take(tmp_path / "view.lock")
    start = time.monotonic()
    with pytest.raises(BlockingIOError):
        viewlock.take(tmp_path / "view.lock", wait=0.2)
    took = time.monotonic() - start
    lock.close()
    assert 0.2 <= took < viewlock.TAKE_S


# ---- the command ------------------------------------------------------------------------

@pytest.mark.parametrize("extra,says", [
    (("--carry", "DIR"), "--carry needs --name"),
    (("--name", "Pat"), "--name and --new need --carry"),
    (("--new",), "--name and --new need --carry"),
])
def test_usage_errors(tmp_path, monkeypatch, capsys, extra, says):
    monkeypatch.setattr(follower, "follow", lambda a: 0)
    with pytest.raises(SystemExit) as e:
        follower.main([str(tmp_path / "l"), "--follow", "--state", str(tmp_path / "s"), "--channel", "owner",
                       "--channels-file", str(tmp_path / "c"), "--title", "Pat 13:00", *extra])
    assert e.value.code == 2 and says in capsys.readouterr().err


# ---- a carry that cannot stop the seat, and no feed left behind ------------------

@pytest.mark.parametrize("broken", [
    {"v": 1, "msg_id": 901},                                                                    # cut short
    {"v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": "901", "seq": 1, "page": "x"},
    {"v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 901, "seq": None, "page": "x"},
    {"v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": True, "seq": 1, "page": "x"},
])
def test_a_carry_that_is_not_whole_is_no_carry(seat, broken):
    """Read as it stood, a file cut short stopped every session of the seat at
    its start with a KeyError, and no heir could mend it."""
    seat.session("s1", step("one"))
    (seat.dir / "carry.json").write_text(json.dumps(broken))
    assert seat.session("s2", step("two")) == 0
    assert "a new app: no carry\n" in seat.log("s2")
    seq = 2 if broken.get("seq") == 1 else 1        # the seat's highest is taken when it is there
    assert seat.seqs() == [(901, 1), (902, seq)] and seat.carry()["msg_id"] == 902
    assert follower.whole(seat.carry()) and not follower.whole(broken)


def test_a_new_app_at_a_start_lets_the_old_apps_live_words_go(seat):
    """A killed session said no goodbye. Its feed hangs on the seat's lock, which
    the next session holds, so the bot would keep it for good; it keeps two."""
    seat.session("s1", step("one"))
    seat.sender.feeds.clear()
    assert seat.session("s2", step("two"), extra=("--new",)) == 0
    assert seat.sender.feeds == [(901, False), (902, True), (902, False)]


def test_a_start_that_carries_on_stops_no_feed(seat):
    seat.session("s1", step("one"))
    seat.sender.feeds.clear()
    seat.session("s2", step("two"))
    assert seat.sender.feeds == [(901, True), (901, False)]


def test_an_old_feed_that_cannot_be_stopped_is_noted_and_the_view_goes_on(seat):
    seat.session("s1", step("one"))
    real = seat.sender.feed

    def feed(msg_id, on):
        if (msg_id, on) == (901, False):
            raise follower.Refused("dc-xdc-realtime exit 3: busy")
        return real(msg_id, on)

    seat.sender.feed = feed
    assert seat.session("s2", step("two"), extra=("--new",)) == 0
    assert "the old app's live words may still be on: dc-xdc-realtime exit 3: busy\n" in seat.log("s2")
    assert seat.seqs()[-1] == (902, 2)


def test_the_note_of_a_newer_app_outlives_a_bind_that_fails(seat):
    """Cleared before the bind, a refused send lost the note, and the next
    session wrote on in the older app while the tab showed the newer."""
    seat.session("s1", step("one"))
    (seat.dir / "newer.json").write_text(json.dumps({"v": 1, "msg_id": 950}))
    real = seat.sender.send_file

    def refuse(*_):
        raise follower.Refused("dc-send-file exit 3: busy")

    seat.sender.send_file = refuse
    assert seat.session("s2", step("two")) == 3
    assert (seat.dir / "newer.json").exists() and seat.carry()["msg_id"] == 901
    seat.sender.send_file = real
    assert seat.session("s3", step("three")) == 0
    assert "a new app: a newer app\n" in seat.log("s3") and not (seat.dir / "newer.json").exists()
    assert seat.carry()["msg_id"] == 902
