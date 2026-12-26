"""Tests for the session view's move: the seat feeds the Session View he has open."""
import itertools
import json
import os
import stat

import pytest

from sessionphone import viewlock
from sessionphone.view import follower

TS = "2026-12-20T12:00:00.000Z"
FPR = "DF15CC7719160638C3E234B4D9618EDFE52E06EE"
OWNER = f"owner  luke@example.net  key:{FPR}\n"
NOW = 1798181000            # the wall clock's second at a test's start
OLD = 700                   # an app of the chat that the seat did not send in this test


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


def reply(text):
    return {"type": "assistant", "timestamp": TS, "message": {"role": "assistant", "content": [
        {"type": "text", "text": text}]}}


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Sender:
    """The bot: `gone` holds the apps it refuses, `fail` what the next updates raise."""

    def __init__(self):
        self.files, self.updates, self.lives, self.did = [], [], [], []
        self.gone, self.fail, self.after, self.view = set(), [], None, None

    def send_file(self, channel, path, text):
        self.files.append(path)
        return 12, 900 + len(self.files)

    def update(self, msg_id, payload, summary_line):
        self.did.append(("update", msg_id))
        if self.fail:
            raise self.fail.pop(0)
        if msg_id in self.gone:
            raise follower.Refused("dc-xdc-update exit 3: REFUSED")
        self.updates.append((msg_id, json.loads(json.dumps(payload)), summary_line))
        if self.after:
            raise self.after

    def realtime(self, msg_id, payload):
        self.lives.append((msg_id, payload))
        return True

    def feed(self, msg_id, on):
        self.did.append(("on" if on else "off", msg_id))


class Args:
    name, new, channel = "Pat", False, "owner"


class Seat:
    """One seat, its follower built and started as follow() does, on fake clocks."""

    def __init__(self, tmp):
        self.tmp, self.sender, self.notes = tmp, Sender(), []
        self.clock, self.wall = Clock(1000.0), Clock(float(NOW))
        self.channels = tmp / "bot" / "channels.txt"
        self.channels.parent.mkdir()
        self.channels.write_text(OWNER, encoding="utf-8")
        self.channels.chmod(0o600)
        self.opens = tmp / "bot" / "xdc-open.json"
        self.carry = None

    def log(self, sid, *records):
        path = self.tmp / f"{sid}.jsonl"
        if not path.exists():
            records = (human("launcher"), *records)
        with open(path, "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in records))
        return str(path)

    def start(self, sid="s1", *records, new=False, carry=True):
        self.stop()
        path = self.log(sid, *records)
        self.carry = follower.Carry(self.tmp / "carry", wait=0.1) if carry else None
        assert self.carry is None or self.carry.take()
        fol = follower.Follower(path, str(self.tmp / sid), self.sender, str(self.channels), "owner",
                                f"Pat {sid}", clock=self.clock, wall=self.wall, note=self.notes.append,
                                carry=self.carry)
        if carry:
            a = Args()
            a.new, a.state, a.channels_file = new, str(self.tmp / sid), str(self.channels)
            follower.open_carried(fol, self.carry, a, self.notes.append)
        else:
            follower.disown(fol)
            fol.bind(str(self.tmp / "own.xdc"), "own")
        if not fol.look():
            fol.words(True)
        return fol

    def stop(self):
        if self.carry is not None:
            self.carry.release()
            self.carry = None

    def run(self, fol, passes=20):
        for _ in range(passes):
            fol.tick()
            self.clock.t += 0.25
            self.wall.t += 0.25

    def open(self, msg, at=None, chat="12"):
        """He opens MSG: the bot writes its file, whole."""
        at = int(self.wall()) + 1 if at is None else at
        self.write(json.dumps({"v": 1, "open": {chat: {"msg": msg, "at": at}}}))

    def write(self, text):
        tmp = self.opens.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.opens)

    def kept(self):
        return json.loads((self.tmp / "carry" / "carry.json").read_text())

    def edit(self, **fields):
        (self.tmp / "carry" / "carry.json").write_text(json.dumps({**self.kept(), **fields}))

    def lines(self, sid="s1"):
        return [json.loads(line) for line in (self.tmp / sid / "sent.jsonl").read_bytes().splitlines()]

    def state(self, sid="s1"):
        return json.loads((self.tmp / sid / "state.json").read_text())

    def got(self, msg):
        return [e for m, p, _s in self.sender.updates if m == msg for e in p["events"]]

    def moves(self):
        return [n for n in self.notes if n.startswith("moved: ")]


@pytest.fixture
def seat(tmp_path):
    s = Seat(tmp_path)
    yield s
    s.stop()


def names(events):
    return [e.get("label") or e.get("text") or e["type"] for e in events]


def grows(seqs):
    return all(b > a for a, b in itertools.pairwise(seqs))


# ---- keep and deliver -----------------------------------------------------------

def test_the_file_holds_the_events_sent_in_order(seat):
    fol = seat.start("s1", step("one"), reply("two \u00e9\n\r\u2028 lines"))
    seat.run(fol)
    seat.log("s1", step("three"))
    seat.run(fol)
    got = seat.got(901)
    assert got[0]["type"] == "session" and "moved" not in got[0]
    assert names(got[1:]) == ["one", "two \u00e9\n\r\u2028 lines", "three"]
    assert seat.lines() == got[1:]                      # the session event is no line of it
    assert seat.state()["apps"] == {"901": {"place": 3}}
    assert [s for _m, _p, s in seat.sender.updates] == ["Replied", "three"]


def test_without_a_carry_the_same_path_and_no_session_event(seat):
    fol = seat.start("s1", step("one"), carry=False)
    seat.run(fol)
    assert names(seat.got(901)) == ["one"] and names(seat.lines()) == ["one"]


@pytest.mark.parametrize("carry", [True, False])
def test_a_stop_between_keep_and_send_sends_at_the_next_start(seat, carry):
    fol = seat.start("s1", step("one"), carry=carry)
    fol.read()
    fol.keep(fol.batch())
    assert seat.sender.updates == [] and seat.state()["offset"] == os.path.getsize(seat.tmp / "s1.jsonl")
    fol = seat.start("s1", carry=carry)
    seat.run(fol)
    assert names(seat.got(901)) == ["session"] * carry + ["one"]
    assert names(seat.lines()) == ["one"]


def test_a_stop_between_send_and_save_sends_twice_and_loses_nothing(seat):
    seat.sender.after = KeyboardInterrupt()
    fol = seat.start("s1", step("one"))
    with pytest.raises(KeyboardInterrupt):
        seat.run(fol)
    seat.sender.after = None
    fol = seat.start("s1", step("two"))
    seat.run(fol)
    assert names(seat.got(901)) == ["session", "one", "session", "one", "two"]
    assert grows([p["seq"] for _m, p, _s in seat.sender.updates])
    assert names(seat.lines()) == ["one", "two"]


def test_a_stop_between_the_file_and_the_state_keeps_each_line_once(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    with open(seat.tmp / "s1" / "sent.jsonl", "a") as f:       # written, and the state never knew
        f.write(json.dumps({"type": "step", "label": "two"}) + '\n{"type": "st')
    fol = seat.start("s1", step("two"))
    seat.run(fol)
    assert names(seat.lines()) == ["one", "two"] and names(seat.got(901)) == ["session", "one", "two"]


def test_a_place_past_the_files_end_holds_nothing_back(seat):
    fol = seat.start("s1", step("one"), step("two"))
    seat.run(fol)
    (seat.tmp / "s1" / "sent.jsonl").unlink()
    fol = seat.start("s1", step("three"))
    seat.run(fol)
    assert names(seat.got(901))[-1] == "three"


def test_the_files_are_the_owners_alone(seat, monkeypatch):
    own = seat.tmp / "s1"
    own.mkdir()
    (own / "follower.log").write_text("old\n")
    (own / "follower.log").chmod(0o644)
    mask = os.umask(0o022)
    try:
        seat.run(seat.start("s1", step("one")))

        def modes():
            return {n: stat.S_IMODE((own / n).stat().st_mode) for n in ("state.json", "sent.jsonl", "follower.log")}

        assert set(modes().values()) == {0o600}
        for n in modes():
            (own / n).chmod(0o644)
        seat.start("s1")
        assert set(modes().values()) == {0o600}
        # and a log that follow() itself creates
        seat.stop()
        monkeypatch.setattr(follower, "DcSender", lambda: seat.sender)
        monkeypatch.setattr(follower, "alive", lambda pid: False)
        monkeypatch.setattr(follower.signal, "signal", lambda *_: None)
        assert follower.main([seat.log("s2"), "--follow", "--state", str(seat.tmp / "s2"), "--channel", "owner",
                              "--channels-file", str(seat.channels), "--title", "Pat", "--pid", "1"]) == 0
        assert stat.S_IMODE((seat.tmp / "s2" / "follower.log").stat().st_mode) == 0o600
    finally:
        os.umask(mask)


def test_an_update_holds_at_most_max_bytes(seat, monkeypatch):
    monkeypatch.setattr(follower.Follower, "MAX_BYTES", 1000)
    texts = [f"{i} " + "\u00e9" * 100 for i in range(20)]
    seat.run(seat.start("s1", *map(reply, texts)), 80)
    sizes = [len(json.dumps(p["events"], ensure_ascii=False).encode()) for _m, p, _s in seat.sender.updates]
    assert len(sizes) > 2 and max(sizes) <= 1000 and min(sizes[:-1]) > 700      # full, and not over
    assert names(seat.got(901)) == ["session", *texts]


def test_half_an_emoji_in_the_log_does_not_stop_the_view(seat):
    r"""A lone \ud83d is good JSON and no UTF-8: the view ended at its first write of one."""
    half = "\ud83d"
    fol = seat.start("s1", reply(f"a {half} b"), step(f"look {half}"), human(f"{half} typed"), reply("after"))
    seat.run(fol)
    assert fol.closed is None
    assert names(seat.got(901)) == ["session", "a ? b", "look ?", "? typed", "after"]
    assert half not in json.dumps(seat.sender.lives, ensure_ascii=False)


# ---- the move ---------------------------------------------------------------------

def test_a_move_sends_again_what_was_sent_and_a_move_back_only_the_rest(seat):
    fol = seat.start("s1")
    for label in ("one", "two", "three"):
        seat.log("s1", step(label))
        seat.run(fol)
    assert len(seat.sender.updates) == 3
    seat.open(OLD)
    fol.tick()                                          # within that pass
    ((msg, payload, summary),) = seat.sender.updates[3:]
    assert msg == OLD and names(payload["events"]) == ["session", "one", "two", "three"] and summary == "three"
    assert payload["events"][0] == {"type": "session", "title": "Pat s1", "at": fol.started, "moved": True}
    assert seat.sender.lives[-1][0] == OLD              # the live state is said again there
    assert seat.moves() == [f"moved: msg 901 to msg {OLD}, he has it open"]
    assert (seat.kept()["msg_id"], seat.kept()["page"], seat.kept()["updates"]) == (OLD, None, 1)
    assert seat.kept()["counts"] == {"901": 3}
    seat.log("s1", step("four"))
    seat.run(fol)
    n = len(seat.sender.updates)
    seat.open(901)
    fol.tick()
    ((msg, payload, _s),) = seat.sender.updates[n:]
    assert msg == 901 and names(payload["events"]) == ["four"]      # and no second session event
    assert seat.kept()["counts"] == {str(OLD): 2} and seat.kept()["updates"] == 4
    assert len(seat.sender.files) == 1
    assert grows([p["seq"] for _m, p, _s in seat.sender.updates])


def test_the_live_words_are_let_go_then_taken(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.sender.did.clear()
    seat.open(OLD)
    seat.run(fol)
    assert seat.sender.did == [("off", 901), ("on", OLD), ("update", OLD)]


def test_a_start_looks_at_the_opening_too(seat):
    seat.run(seat.start("s1", step("one")))
    seat.open(OLD)
    seat.sender.did.clear()
    fol = seat.start("s2", step("two"))
    assert seat.sender.did == [("off", 901), ("on", OLD)]       # taken once
    seat.run(fol)
    assert names(seat.got(OLD)) == ["session", "two"] and len(seat.got(901)) == 2


def test_a_page_of_none_is_no_reason_for_a_new_app(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.open(OLD)
    seat.run(fol)
    seat.run(seat.start("s2", step("two")))
    assert len(seat.sender.files) == 1 and names(seat.got(OLD)) == ["session", "one", "session", "two"]
    assert "moved" not in seat.got(OLD)[2]              # s2 began there


def sends(seat):
    """The sender's calls from now on, as (second, what, message)."""
    times, update, realtime = [], seat.sender.update, seat.sender.realtime
    seat.sender.update = lambda *a: times.append((seat.clock(), "update", a[0])) or update(*a)
    seat.sender.realtime = lambda *a: times.append((seat.clock(), "live", a[0])) or realtime(*a)
    return times


def test_a_replay_says_the_live_state_first_and_keeps_its_pace(seat, monkeypatch):
    monkeypatch.setattr(follower.Follower, "MAX_BYTES", 1000)
    texts = [f"{i} " + "x" * 200 for i in range(20)]
    fol = seat.start("s1", *map(reply, texts))
    seat.run(fol, 80)
    times, start = sends(seat), seat.clock()
    seat.open(OLD)
    seat.run(fol, 20)
    seat.log("s1", step("meanwhile"))                   # what is new waits its turn, and goes too
    seat.run(fol, 60)
    assert times[0] == (start, "live", OLD) and times[1] == (start, "update", OLD)
    at = [t for t, what, _m in times if what == "update"]
    assert len(at) > 4 and all(b - a >= fol.GAP for a, b in itertools.pairwise(at))
    assert at[-1] - at[0] < fol.GAP * len(at) + 1       # and no slower than that
    assert names(seat.got(OLD)) == ["session", *texts, "meanwhile"]


def test_new_lines_do_not_hold_up_a_replay(seat, monkeypatch):
    monkeypatch.setattr(follower.Follower, "MAX_BYTES", 1000)
    texts = [f"{i} " + "x" * 200 for i in range(20)]
    fol = seat.start("s1", *map(reply, texts))
    seat.run(fol, 80)
    seat.open(OLD)
    fol.tick()
    seat.clock.t += fol.GAP
    seat.log("s1", step("just now"))                    # read in this pass: alone it would wait FIRST_WAIT
    n = len(seat.got(OLD))
    fol.tick()
    assert len(seat.got(OLD)) > n and names(seat.lines())[-1] == "just now"


def test_a_move_does_not_wait_for_the_old_apps_gap(seat):
    fol = seat.start("s1", step("one"))
    while not seat.sender.updates:
        seat.run(fol, 1)
    seat.open(OLD)
    fol.tick()
    assert names(seat.got(OLD)) == ["session", "one"]


def test_the_end_sends_all_that_is_left_at_once(seat, monkeypatch):
    monkeypatch.setattr(follower.Follower, "MAX_BYTES", 1000)
    texts = [f"{i} " + "x" * 200 for i in range(20)]
    fol = seat.start("s1", *map(reply, texts))
    seat.run(fol, 80)
    seat.open(OLD)
    fol.tick()
    seat.log("s1", step("last"))
    fol.finish()
    assert names(seat.got(OLD)) == ["session", *texts, "last"]


def test_a_live_state_the_bot_did_not_take_is_tried_once_a_pass(seat):
    fol = seat.start("s1", step("one"))
    times = sends(seat)
    seat.sender.realtime = lambda *a: times.append((seat.clock(), "live", a[0]))    # -> None: not started
    seat.run(fol, 5)
    assert len(times) == 5


def test_a_strangers_opening_changes_nothing(seat):
    """Anybody in a chat of two with the bot can open a Session View: his row stands in the file too."""
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    at = int(seat.wall()) + 1

    def rows(**chats):
        seat.write(json.dumps({"v": 1, "open": {c[1:]: {"msg": m, "at": t} for c, (m, t) in chats.items()}}))

    rows(c13=(555, at + 9), c12=(901, at))
    seat.run(fol)
    assert seat.moves() == [] and seat.kept()["msg_id"] == 901
    rows(c13=(555, at + 9), c12=(OLD, at), c14=(556, at + 9))
    seat.run(fol)
    assert seat.moves() == [f"moved: msg 901 to msg {OLD}, he has it open"]
    assert {m for m, _p, _s in seat.sender.updates} == {901, OLD}


@pytest.mark.parametrize("case", ["moves", "same app", "before the last new app", "newer.json", "full", "other chat"])
def test_each_condition_alone_keeps_the_seat_where_it_is(seat, case):
    seat.run(seat.start("s1", step("one")))
    seat.stop()
    seat.edit(sent_at=NOW, counts={str(OLD): follower.CARRY_LIMIT - (case != "full")})
    fol = seat.start("s1")
    assert seat.moves() == []
    if case == "newer.json":
        seat.carry.note_newer(OLD)
    seat.open(901 if case == "same app" else OLD, chat="13" if case == "other chat" else "12",
              at=NOW if case == "before the last new app" else NOW + 1)
    seat.run(fol)
    assert len(seat.moves()) == (case == "moves")
    assert seat.kept()["msg_id"] == (OLD if case == "moves" else 901)


def test_a_full_app_he_opens_again_makes_no_loop(seat):
    seat.run(seat.start("s1", step("one")))
    seat.stop()
    seat.edit(updates=follower.CARRY_LIMIT)
    fol = seat.start("s2", step("two"))
    assert len(seat.sender.files) == 2 and seat.kept()["counts"] == {"901": follower.CARRY_LIMIT}
    seat.open(901)
    seat.run(fol, 20)
    seat.run(seat.start("s3", step("three")), 20)
    assert len(seat.sender.files) == 2 and seat.moves() == [] and seat.kept()["msg_id"] == 902


def test_a_new_app_asked_for_is_not_left_for_an_older_opening(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.open(OLD, at=int(seat.wall()) - 1)
    seat.run(fol)
    assert seat.kept()["msg_id"] == OLD
    fol = seat.start("s2", step("two"), new=True)
    assert seat.kept()["sent_at"] == int(seat.wall())
    seat.run(fol, 20)
    assert len(seat.sender.files) == 2 and seat.kept()["msg_id"] == 902 and len(seat.moves()) == 1


def test_a_view_without_the_carry_never_moves(seat):
    fol = seat.start("s1", step("one"), carry=False)
    seat.open(OLD)
    seat.run(fol)
    assert {m for m, _p, _s in seat.sender.updates} == {901} and seat.moves() == []


# ---- a move the bot is slow to answer ----------------------------------------------

def test_a_late_move_waits_there(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.sender.fail = [follower.Late("dc-xdc-update gave no answer in 40 s")]
    seat.open(OLD, at=NOW + 50)
    seat.run(fol, 8)
    assert len(seat.moves()) == 1 and seat.kept()["msg_id"] == OLD and seat.got(OLD) == []
    seat.run(fol, 20)
    assert names(seat.got(OLD)) == ["session", "one"]


def test_what_was_late_for_one_app_is_not_sent_to_the_next(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.sender.fail = [follower.Late("dc-xdc-update gave no answer in 40 s")]
    seat.open(OLD, at=NOW + 50)
    seat.run(fol, 8)
    seat.log("s1", step("two"))
    seat.open(901, at=NOW + 90)
    seat.run(fol, 40)
    assert names(seat.got(901)) == ["session", "one", "two"] and seat.got(OLD) == []


# ---- a move refused -----------------------------------------------------------------

def test_a_refused_move_goes_back_and_is_not_tried_again(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    page = seat.kept()["page"]
    seat.sender.gone.add(OLD)
    seat.open(OLD, at=NOW + 50)
    seat.sender.did.clear()
    seat.run(fol)
    assert fol.closed is None and len(seat.moves()) == 1
    assert seat.sender.did == [("off", 901), ("on", OLD), ("update", OLD), ("off", OLD), ("on", 901)]
    assert (seat.kept()["msg_id"], seat.kept()["page"]) == (901, page) and page
    assert f"msg {OLD} refused the move, back to msg 901: dc-xdc-update exit 3: REFUSED" in seat.notes
    seat.log("s1", step("two"))
    seat.run(fol)
    fol = seat.start("s1")                              # nor by the same session, started again
    seat.run(fol)
    assert names(seat.got(901)) == ["session", "one", "two"] and len(seat.moves()) == 1
    seat.sender.gone.clear()
    seat.open(OLD, at=NOW + 51)                         # a later opening of the same app
    seat.run(fol)
    assert len(seat.moves()) == 2 and names(seat.got(OLD)) == ["session", "one", "two"]
    assert len(seat.sender.files) == 1


def test_a_move_with_nothing_to_send_yet_can_still_go_back(seat):
    fol = seat.start("s1")
    seat.sender.gone.add(OLD)
    seat.open(OLD)
    seat.run(fol)
    assert seat.kept()["msg_id"] == OLD and seat.sender.updates == []
    seat.log("s1", step("one"))
    seat.run(fol)
    assert fol.closed is None and names(seat.got(901)) == ["session", "one"]
    assert "moved" not in seat.got(901)[0]


def test_a_refusal_is_noted_against_the_opening_it_was(seat, monkeypatch):
    """He opens another app between the look and the move: that one is still followed."""
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    seat.sender.gone.add(OLD)
    asked = []
    monkeypatch.setattr(fol, "opened", lambda: asked.append(1) or ((OLD, NOW + 50) if len(asked) == 1 else (650, NOW + 51)))
    seat.run(fol)
    assert seat.kept()["msg_id"] == 650 and names(seat.got(650)) == ["session", "one"]


# ---- the bot's file --------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    None, "", "{", "[1]", "\udcff", '{"v": 2, "open": {"12": {"msg": 700, "at": 1798189999}}}',
    '{"v": 1}', '{"v": 1, "open": [12]}', '{"v": 1, "open": {"12": 700}}',
    '{"v": 1, "open": {"12": {"msg": "700", "at": 1798189999}}}',
    '{"v": 1, "open": {"12": {"msg": true, "at": 1798189999}}}',
    '{"v": 1, "open": {"12": {"msg": 700}}}',
    '{"v": 1, "open": {"12": {"msg": 700, "at": "1798189999"}}}',
])
def test_a_file_that_is_no_opening_moves_nothing(seat, text):
    if text is not None:
        seat.opens.write_bytes(text.encode("utf-8", "surrogateescape"))
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    assert fol.opened() is None and seat.moves() == [] and names(seat.got(901)) == ["session", "one"]
    seat.open(OLD, at=1798189999)                       # the control: a whole file moves it
    seat.run(fol)
    assert len(seat.moves()) == 1


def test_the_file_is_read_only_when_it_changed(seat, monkeypatch):
    fol = seat.start("s1")
    seat.open(901)
    reads, real = [], follower._json_v1
    monkeypatch.setattr(follower, "_json_v1", lambda p: reads.append(p) or real(p))
    seat.run(fol)
    assert reads == [str(seat.opens)]


# ---- the seq and the count ----------------------------------------------------------------

def test_the_seq_is_the_clocks_second_and_grows_when_the_clock_does_not(seat):
    fol = seat.start("s1")
    seqs = []
    for back in (0, 0, 5000, 0):
        seat.wall.t = float(NOW - back)
        seat.log("s1", step("x"))
        fol.read()
        fol.flush()
        seqs.append(seat.sender.updates[-1][1]["seq"])
    assert seqs == [NOW, NOW + 1, NOW + 2, NOW + 3]
    seat.wall.t = NOW - 5000.0                          # a new app keeps the seq
    fol = seat.start("s2", step("y"), new=True)
    fol.read()
    fol.flush()
    assert seat.sender.updates[-1][0] == 902 and seat.sender.updates[-1][1]["seq"] == NOW + 4


def drawn(seat, msg):
    """What the page draws: an update whose seq is above the last it drew."""
    last, events = 0, []
    for m, p, _s in seat.sender.updates:
        if m == msg and p["seq"] > last:
            last = p["seq"]
            events += p["events"]
    return names(events)


def test_all_is_drawn_when_the_clock_was_set_back_an_hour(seat):
    """The highest seq is the seat's: a new session and a move go on above it."""
    seat.run(seat.start("s1", step("one")))
    seat.open(OLD)
    seat.run(seat.start("s1", step("two")))
    sent = seat.kept()["seq"]
    seat.wall.t -= 3600
    fol = seat.start("s2", step("three"))
    seat.run(fol)
    assert seat.kept()["seq"] == sent + 1
    seat.open(901, at=NOW + 99)
    seat.run(fol)
    assert drawn(seat, 901) == ["session", "one", "session", "three"]
    assert drawn(seat, OLD) == ["session", "one", "two", "session", "three"]


def test_a_carry_that_is_not_whole_still_gives_its_seq(seat):
    seat.run(seat.start("s1", step("one")))
    seat.stop()
    kept = seat.kept()
    del kept["page"]
    (seat.tmp / "carry" / "carry.json").write_text(json.dumps(kept))
    seat.wall.t -= 3600
    fol = seat.start("s2", step("two"))
    assert "a new app: no carry" in seat.notes and fol.updates == 0
    seat.run(fol)
    assert [p["seq"] for m, p, _s in seat.sender.updates if m == 902] == [kept["seq"] + 1]


@pytest.mark.parametrize("wall,seq", [(NOW, NOW), (5, 23)])
def test_a_carry_of_today_goes_on_in_its_app(seat, wall, seq):
    (seat.tmp / "carry").mkdir()
    (seat.tmp / "carry" / "carry.json").write_text(json.dumps({
        "v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 850, "seq": 22,
        "page": follower.page_sum()}))
    seat.wall.t = float(wall)
    fol = seat.start("s1", step("one"))
    assert fol.updates == 22 and fol.sent_at == 0
    fol.read()
    fol.flush()
    assert seat.sender.files == [] and [(m, p["seq"]) for m, p, _s in seat.sender.updates] == [(850, seq)]
    assert seat.kept()["updates"] == 23
    seat.run(seat.start("s2", step("two")))             # the clock's seq is not taken for a count
    assert seat.sender.files == []


def test_a_state_of_today_loads_and_says_its_start_once(seat):
    path = seat.log("s1", step("one"))
    (seat.tmp / "carry").mkdir()
    (seat.tmp / "carry" / "carry.json").write_text(json.dumps({
        "v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 850, "seq": 22,
        "page": follower.page_sum()}))
    (seat.tmp / "s1").mkdir()
    (seat.tmp / "s1" / "state.json").write_text(json.dumps({
        "v": 1, "channel": "owner", "key": FPR, "chat_id": 12, "msg_id": 850, "offset": os.path.getsize(path),
        "seq": 22, "first_prompt_seen": True, "skipped": 1, "heard_seq": None, "page": "p", "marked": True}))
    fol = seat.start("s1", step("two"))
    seat.run(fol)
    assert names(seat.got(850)) == ["two"] and "marked" not in seat.state()
    seat.open(OLD)
    seat.run(fol)
    assert names(seat.got(OLD)) == ["session", "two"]


def test_twenty_counts_are_kept_the_longest_unused_gone_first(seat):
    fol = seat.start("s1", step("one"))
    seat.run(fol)
    for msg in [*range(1, 21), 901, 21, 22]:            # 901 is used again: it outlives 1
        seat.open(msg)
        seat.run(fol, 5)
        assert seat.kept()["msg_id"] == msg
    assert list(seat.kept()["counts"]) == [str(m) for m in [*range(3, 21), 901, 21]]


def test_the_lock_is_the_seats_through_a_move(seat):
    fol = seat.start("s1", step("one"))
    seat.open(OLD)
    seat.run(fol)
    assert viewlock.held(seat.carry.lock_path) and seat.sender.view == seat.carry.lock_path
