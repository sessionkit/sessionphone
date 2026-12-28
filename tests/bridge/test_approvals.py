"""His signed answer to a request (DC_APPROVAL_CHECK): judged against our own
copy, said in the chat, and never a yes by accident.

Fakes only: no account, no rpc-server, no real check, nothing started.
"""
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
import types

import pytest

from sessionphone.bridge import approvals, bot

MID = "<1907238896.1001.1@example.org>"
LOAD = bot.channels.load        # `line` stands in for it


def mail(kind="start", mid=MID, extra="", signed=True, body="do: start-agent\n"):
    head = f"From: Ann <ann@example.org>\nSubject: Start her\nMessage-ID: {mid}\nType: {kind}\n{extra}"
    if signed:
        head += "X-Session-Signature: v=2; a=sshsig;\n b=AAAA\n"
    return (head + "\n" + body).encode()


def answer(signs=MID, kind="approval", extra=""):
    return f"Type: {kind}\nSigns: {signs}\nSignature: BBBB\n{extra}\nyes\n".encode()


@pytest.fixture
def checker(tmp_path):
    """A stand-in check: says what tmp_path/say holds, exits as its first word
    says, and copies what it was given."""
    prog = tmp_path / "check.py"
    prog.write_text(
        "import pathlib, shutil, sys\n"
        f"here = pathlib.Path({str(tmp_path)!r})\n"
        "if sys.argv[1] == 'key':\n"
        "    with open(here / 'got-keys', 'a') as f: f.write(pathlib.Path(sys.argv[2]).read_text() + '\\n')\n"
        "else:\n"
        "    assert sys.argv[1] == 'approval'\n"
        "    shutil.copy(sys.argv[2], here / 'got-request'); shutil.copy(sys.argv[3], here / 'got-answer')\n"
        "code, said = (here / 'say').read_text().split(' ', 1)\n"
        "sys.stdout.write(said); sys.exit(int(code))\n")

    def says(code, said):
        (tmp_path / "say").write_text(f"{code} {said}")
    says(0, "yes: Ann signed it with her app key: start-agent tess on hub\n")
    return types.SimpleNamespace(command=f"{sys.executable} {prog}", says=says, dir=tmp_path)


@pytest.fixture
def desk(checker, tmp_path):
    return approvals.Desk(checker.command, tmp_path / "home" / "approvals")


def put(tmp_path, data, name="in.eml"):
    p = tmp_path / name
    p.write_bytes(data)
    return p


def judged(desk, tmp_path, data=None, chat=7, kind="Single", encrypted=True):
    return desk.judge(put(tmp_path, answer() if data is None else data), chat, kind, encrypted)


def test_a_yes_is_checked_against_our_own_copy(desk, checker, tmp_path):
    req = put(tmp_path, mail(), "request.eml")
    copy = desk.keep(req, 7)
    assert copy.read_bytes() == mail() and copy != req
    req.write_bytes(b"changed since")
    v = judged(desk, tmp_path)
    assert v.word == "yes" and v.why == "Ann signed it with her app key: start-agent tess on hub"
    assert "Nothing was started" in v.text()
    assert (checker.dir / "got-request").read_bytes() == mail()
    assert (checker.dir / "got-answer").read_bytes() == answer()


def test_the_copy_is_private(desk, tmp_path):
    copy = desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    assert copy.stat().st_mode & 0o077 == 0
    assert copy.parent.stat().st_mode & 0o077 == 0 and desk.folder.stat().st_mode & 0o077 == 0


def test_a_no_carries_its_reason(desk, checker, tmp_path):
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    checker.says(1, "no: it ended at 08:00.\n")
    v = judged(desk, tmp_path)
    assert (v.word, v.why) == ("no", "it ended at 08:00")
    assert v.text() == "It does not count: it ended at 08:00."


@pytest.mark.parametrize("code, said", [
    (1, "yes: signed\n"), (0, "no: not signed\n"), (0, ""), (0, "yes\n"), (0, "yes:\n"), (0, "yes: \u202e\n"),
    (2, "yes: signed\n"), (2, "could not look: no list\n"), (0, "unchecked: no list\n"), (0, "yes: a\nno: b\n"), (0, "Yes: signed\n")])
def test_an_unclear_check_is_never_a_yes(desk, checker, tmp_path, code, said):
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    checker.says(code, said)
    assert judged(desk, tmp_path).word == "unchecked"


def test_a_check_that_could_not_look_says_why(desk, checker, tmp_path):
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    checker.says(2, "unchecked: his list of keys is not here\n")
    v = judged(desk, tmp_path)
    assert (v.word, v.why) == ("unchecked", "his list of keys is not here")
    assert v.text() == "I could not check it: his list of keys is not here. Nothing was started."


def test_a_check_that_hangs_or_is_missing_is_never_a_yes(tmp_path):
    def hangs(*a, **k):
        raise subprocess.TimeoutExpired(a, k["timeout"])
    for desk, why in ((approvals.Desk("x", tmp_path / "a", run=hangs), "no answer in 20 s"),
                      (approvals.Desk(str(tmp_path / "none"), tmp_path / "b"), "did not start"),
                      (approvals.Desk("'open quote", tmp_path / "c"), "DC_APPROVAL_CHECK cannot be read")):
        desk.keep(put(tmp_path, mail(), "request.eml"), 7)
        v = judged(desk, tmp_path)
        assert v.word == "unchecked" and why in v.why


@pytest.mark.parametrize("change, why", [
    ({"chat": 8}, "no such request to this chat"),
    ({"kind": "Group"}, "a chat of two"),
    ({"kind": None}, "a chat of two"),
    ({"encrypted": False}, "not come encrypted"),
    ({"data": answer(signs="<2.2@example.org>")}, "no such request"),
    ({"data": answer(signs="../../7/x")}, "no such request"),
    ({"data": answer(extra=f"Signs: {MID}\n")}, "does not name one request"),
    ({"data": answer(extra="Type: start\n")}, "its type more than once"),
])
def test_what_does_not_count_never_reaches_the_check(desk, checker, tmp_path, change, why):
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    v = judged(desk, tmp_path, **change)
    assert v.word == "no" and why in v.why
    assert not (checker.dir / "got-answer").exists()


def test_other_files_are_files_like_any(desk, tmp_path):
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    assert judged(desk, tmp_path, data=mail(kind="note")) is None
    assert judged(desk, tmp_path, data=b"\xff\xd8 a picture") is None
    assert judged(desk, tmp_path, data=answer() + b"x" * approvals.MAX_BYTES) is None
    assert desk.judge(None, 7, "Single", True) is None
    assert desk.judge(tmp_path, 7, "Single", True) is None          # a folder
    os.mkfifo(tmp_path / "pipe")
    assert desk.judge(tmp_path / "pipe", 7, "Single", True) is None  # and it does not block


def test_only_a_signed_mail_is_kept(desk, tmp_path):
    for data in (mail(signed=False), mail(kind="approval"), mail(extra="Type: ask\n"), mail(extra=f"Message-ID: {MID}\n"),
                 b"not a mail"):
        assert desk.keep(put(tmp_path, data), 7) is None
    assert not desk.folder.exists()


def test_the_check_runs_in_the_environment_it_is_given(tmp_path):
    got = {}

    def run(argv, **kw):
        got.update(kw, argv=argv)
        return types.SimpleNamespace(returncode=0, stdout=b"yes: ok\n")
    desk = approvals.Desk("~/bin/check --x '~'", tmp_path / "home", run=run, env=lambda: {"PATH": "/there"})
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    assert judged(desk, tmp_path).word == "yes"
    assert got["env"] == {"PATH": "/there"} and got["timeout"] == approvals.CHECK_S == 20
    assert got["argv"][:3] == [os.path.expanduser("~/bin/check"), "--x", "~"]


def test_an_old_request_is_forgotten(checker, tmp_path):
    clock = [1_000_000_000.0]
    desk = approvals.Desk(checker.command, tmp_path / "home", now=lambda: clock[0])
    old = desk.keep(put(tmp_path, mail()), 7)
    os.utime(old, (clock[0], clock[0]))
    clock[0] += approvals.KEEP_S + 1
    new = desk.keep(put(tmp_path, mail(mid="<2.2@example.org>")), 8)      # another chat's
    os.utime(new, (clock[0], clock[0]))
    desk.keep(put(tmp_path, mail(mid="<3.3@example.org>")), 8)
    assert not old.exists() and new.exists()


def test_unset_nothing_is_read_or_kept(tmp_path):
    desk = approvals.Desk(None, tmp_path / "home")
    assert not desk.on
    assert desk.keep(put(tmp_path, mail()), 7) is None and judged(desk, tmp_path) is None
    assert not (tmp_path / "home").exists()


# --- in the bot


class Chat:
    def __init__(self):
        self.sent = []

    def send_message(self, **kw):
        self.sent.append(kw)


@pytest.fixture
def line(monkeypatch, desk, tmp_path):
    """The bot with a kept request in chat 7, and the outbound list saying yes."""
    chat = Chat()
    monkeypatch.setattr(bot, "APPROVALS", desk)
    monkeypatch.setattr(bot, "gate", lambda account, chat_id, listing, what: chat_id)
    monkeypatch.setattr(bot.channels, "load", lambda log=None: None)
    desk.keep(put(tmp_path, mail(), "request.eml"), 7)
    return types.SimpleNamespace(chat=chat, account=types.SimpleNamespace(get_chat_by_id=lambda cid: chat))


def snap(tmp_path, data=None, **kw):
    d = {"file": str(put(tmp_path, answer() if data is None else data)), "show_padlock": True, "download_state": "Done"}
    return types.SimpleNamespace(**{**d, **kw})


INFO = types.SimpleNamespace(chat_type="Single")


def test_the_chat_is_told_and_the_mail_says_it(line, tmp_path):
    got = bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path))
    assert got == {"X-Delta-Chat-Approval": "yes: Ann signed it with her app key: start-agent tess on hub"}
    [said] = line.chat.sent
    assert said["quoted_msg"] == 55 and said["text"].startswith("Checked, and it counts: ")


def test_a_stranger_and_a_file_still_coming_are_not_judged(line, tmp_path):
    assert bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path), ocr=False) == {}
    assert bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path, download_state="Available")) == {}
    assert bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path, data=b"hello")) == {}
    assert line.chat.sent == []


def test_an_answer_that_came_unencrypted_is_a_no(line, tmp_path):
    got = bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path, show_padlock=False))
    assert got == {"X-Delta-Chat-Approval": "no: it did not come encrypted"}
    assert bot.approval_in(line.account, 55, 7, INFO, types.SimpleNamespace(
        file=str(put(tmp_path, answer())), download_state="Done")) == got      # a core that does not say


def test_the_check_and_message_are_found_from_launchds_path(monkeypatch, tmp_path):
    exe = put(tmp_path, b"", "message")
    exe.chmod(0o755)
    monkeypatch.setattr(bot.seatmail, "MESSAGE", str(exe))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert bot.approval_env()["PATH"] == f"{tmp_path}:/usr/bin:/bin"
    assert bot.APPROVALS.env is bot.approval_env


class Done(Exception):
    """Ends main()'s loop at its first sleep: one pass of the outbox."""


@pytest.fixture
def outbox(line, monkeypatch, tmp_path):
    """outbox(JOB, ...): one pass of main()'s loop over them, in a chat 7 that is on the list."""
    class Time:
        def __getattr__(self, name):
            return getattr(time, name)

        def sleep(self, s):
            raise Done
    out, stop, reacted = tmp_path / "outbox", threading.Event(), []
    account = types.SimpleNamespace(
        is_configured=lambda: True, start_io=lambda: None, get_config=lambda k: "bot@test", get_contacts=list,
        get_contact_by_addr=lambda a: None, get_chat_by_id=lambda cid: line.chat,
        get_message_by_id=lambda mid: types.SimpleNamespace(
            id=mid, get_snapshot=lambda: types.SimpleNamespace(chat_id=7),
            send_reaction=lambda *r: reacted.append((mid, r))))
    line.chat.send_message = lambda **kw: line.chat.sent.append(
        {**kw, "bytes": pathlib.Path(kw["file"]).read_bytes()}) or types.SimpleNamespace(id=77)
    for name, value in {
            "check_root": lambda: None, "check_stt": lambda: None, "relink": lambda: None, "OUTBOX": out,
            "Rpc": lambda **kw: contextlib.nullcontext(), "server_choice": lambda: (None, "package", "test"),
            "DeltaChat": lambda rpc: types.SimpleNamespace(get_all_accounts=lambda: [account]),
            "sweep": lambda a: None, "handle_events": lambda a: stop.wait(), "alive_or_exit": lambda t, dog: None,
            "INVITE": None, "CALLS": False, "time": Time()}.items():
        monkeypatch.setattr(bot, name, value)
    monkeypatch.setattr(bot.dc_env, "HOST_PROBLEM", None)
    monkeypatch.setattr(bot.channels, "load", LOAD)
    monkeypatch.setenv("DC_CHANNELS_FILE", str(put(tmp_path, b"ann  chat:7\n", "channels.txt")))
    monkeypatch.setattr(bot, "resolve_chat", lambda account, ref, listing: 7)
    out.mkdir()

    def one_pass(*jobs):
        for n, job in enumerate(jobs):
            (out / f"{n:02}.json").write_text(json.dumps(job))
        with pytest.raises(Done):
            bot.main()
        return reacted
    yield one_pass
    stop.set()


def test_our_copy_is_the_file_that_is_sent(line, outbox, tmp_path):
    """What he is shown is what his answer is held to."""
    req = put(tmp_path, mail(mid="<9.9@example.org>"), "Start Tess on hub.eml")
    outbox({"chat_id": 7, "file": str(req)})
    [sent] = line.chat.sent
    assert sent["filename"] == req.name and sent["bytes"] == req.read_bytes()
    assert sent["file"] == str(bot.APPROVALS._copy(7, "<9.9@example.org>")) != str(req)


def test_a_chat_off_the_list_is_not_written_to(line, monkeypatch, tmp_path):
    def off(account, chat_id, listing, what):
        raise bot.channels.Refused("not listed")
    monkeypatch.setattr(bot, "gate", off)
    got = bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path))
    assert got["X-Delta-Chat-Approval"].startswith("yes: ") and line.chat.sent == []


def test_a_fault_is_never_a_yes_and_never_raises(line, monkeypatch, tmp_path):
    monkeypatch.setattr(bot.APPROVALS, "judge", lambda *a: 1 / 0)
    assert bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path)) == {"X-Delta-Chat-Approval": "unchecked"}
    assert line.chat.sent == []


def test_both_ways_in_judge_before_they_mail():
    """The live path and the start-up sweep: each passes the verdict's header on."""
    src = pathlib.Path(bot.__file__).read_text()
    assert src.count("judged = approval_in(") == 2 and src.count(", judged)\n") == 2 and src.count("headers=judged)") == 1


# --- the phone's key

KEY = "ecdsa-sha2-nistp256 AAAA" + "E2VjZHNh" * 16 + "="
OTHER = "mldsa65-p256@example.com AAAA" + "Gm1sZHNh" * 340 + " Ann's iPhone"
YES, NO, BLIND = "yes: it is on your list, as Ann", "no: it is not on your list yet: SHA256:abc. On your Mac, add it", "unchecked: the list is not signed"


class Phone:
    """A key desk on a clock of its own, with what it did in the chat."""

    def __init__(self, desk, checker, tmp_path):
        self.t, self.did, self.fail, self.log = 1000.0, [], False, []
        self.desk, self.checker, self.dir = desk, checker, tmp_path
        self.keys = self.new()

    def new(self):
        keys = approvals.Keys(self.desk, log=self.log.append, now=lambda: self.t)
        keys.act = self.act
        return keys

    def act(self, what, chat, mid, words):
        if self.fail:
            raise OSError("gone")
        self.did.append((what, chat, mid) + ((words,) if words else ()))

    def request(self, chat=7):
        self.desk.keep(put(self.dir, mail(), "request.eml"), chat)
        self.keys.asked(chat)

    def send(self, mid, text=KEY, chat=7, kind="Single", encrypted=True):
        return self.keys.took(mid, chat, kind, encrypted, text)

    def step(self, said, after=0.0):
        self.checker.says({"y": 0, "n": 1, "u": 2}[said[0]], said + "\n")
        self.t += after
        return self.keys.step()

    def runs(self):
        got = self.dir / "got-keys"
        return got.read_text().splitlines() if got.exists() else []


@pytest.fixture
def phone(desk, checker, tmp_path):
    return Phone(desk, checker, tmp_path)


def test_a_key_that_counts_is_ticked_once(phone):
    phone.request()
    assert phone.send(5)
    assert phone.step(YES) is None and phone.did == [("tick", 7, 5)] and phone.runs() == [KEY]
    assert phone.step(YES, after=900) is None and len(phone.runs()) == 1


def test_a_key_that_does_not_is_answered_once_and_ticked_when_it_does(phone):
    phone.request()
    phone.send(5)
    assert phone.step(NO) == approvals.KEY_SOON_S
    [(what, chat, mid, words)] = phone.did
    assert (what, chat, mid) == ("say", 7, 5)
    assert words == "It is not on your list yet: SHA256:abc. On your Mac, add it. I'll tick your key when it counts."
    phone.step(NO, after=60)
    phone.step(BLIND, after=60)     # the new list, before he signs it: not a word
    assert len(phone.did) == 1
    phone.step(YES, after=60)
    assert phone.did[1:] == [("tick", 7, 5)] and len(phone.runs()) == 4


def test_it_asks_each_minute_then_each_ten_for_a_week(phone):
    phone.request()
    phone.send(5)
    assert phone.step(NO) == 60 and phone.step(NO, after=59) == 1 and len(phone.runs()) == 1
    assert phone.step(NO, after=3541) == 600
    assert phone.step(NO, after=7 * 24 * 3600) is None and not phone.keys.holds(5)
    assert not list(phone.desk.folder.glob("*/*.key"))


def test_with_no_request_in_the_chat_nothing_runs_until_there_is(phone):
    phone.request(chat=8)
    assert phone.send(5) and phone.step(NO) is None
    assert phone.runs() == [] and phone.did == []
    phone.t += 30 * 24 * 3600       # a key sent long before the first request still has its week
    phone.request()
    assert phone.step(NO) == 60 and [d[0] for d in phone.did] == ["say"] and phone.keys.holds(5)


@pytest.mark.parametrize("change", [
    {"kind": "Group"}, {"encrypted": False}, {"text": "hello"}, {"text": ""}, {"text": None},
    {"text": KEY + "\nand hello"}, {"text": "\n".join([KEY] * 5)}, {"text": KEY.replace("AAAA", "BBBB")},
])
def test_what_is_no_key_of_a_chat_of_two(phone, change):
    phone.request()
    assert not phone.send(5, **change)
    assert phone.step(YES) is None and phone.runs() == [] and not phone.keys.holds(5)


def test_two_keys_wait_and_the_oldest_goes(phone):
    phone.request()
    texts = [KEY, OTHER, KEY + "\n" + OTHER]
    for mid, text in enumerate(texts, 1):
        assert phone.send(mid, text)
    assert [m for m in (1, 2, 3) if phone.keys.holds(m)] == [2, 3]


def test_a_key_sent_again_is_asked_about_at_once_on_the_new_message(phone):
    phone.request()
    phone.send(5)
    phone.step(NO)
    phone.send(6)
    phone.step(YES)
    assert phone.did[-1] == ("tick", 7, 6) and not phone.keys.holds(5)


def test_after_a_no_the_ticked_keys_are_asked_about_and_one_loses_its_tick(phone):
    phone.request()
    phone.send(5)
    phone.step(YES)
    phone.keys.doubt(8)             # another chat's no
    assert phone.step(NO) is None and len(phone.runs()) == 1
    phone.keys.doubt(7)
    assert phone.step(BLIND) == 60 and phone.did == [("tick", 7, 5)]    # could not look: it stays
    phone.step(NO, after=60)
    assert [d[0] for d in phone.did] == ["tick", "untick", "say"]


def test_a_tick_that_did_not_go_is_tried_again(phone):
    phone.request()
    phone.send(5)
    phone.fail = True
    assert phone.step(YES) == 60 and phone.did == []
    phone.fail = False
    assert phone.step(YES, after=60) is None and phone.did == [("tick", 7, 5)]


def test_a_tick_that_never_goes_is_given_up_after_a_week_and_not_asked_each_minute(phone):
    """He deleted the key's message: there is nothing to tick."""
    phone.request()
    phone.send(5)
    phone.fail = True
    wait, asked = phone.step(YES), 1
    while wait is not None and asked < 5000:
        wait, asked = phone.step(YES, after=wait), asked + 1
    assert not phone.keys.holds(5) and 1000 < asked < 1100      # 60 in the first hour, then 6 an hour


def test_a_tick_that_cannot_be_taken_off_rests_after_a_week_until_the_next_no(phone):
    phone.request()
    phone.send(5)
    phone.step(YES)
    phone.fail = True
    phone.keys.doubt(7)
    assert phone.step(NO) == 60
    assert phone.step(NO, after=approvals.KEY_KEEP_S + 1) is None and phone.keys.holds(5)
    phone.fail = False
    phone.keys.doubt(7)
    phone.step(NO)
    assert phone.did[-1] == ("untick", 7, 5)


def test_a_key_whose_request_is_forgotten_waits_for_the_next_and_does_not_spin(phone):
    phone.request()
    phone.send(5)
    assert phone.step(NO) == 60
    [copy] = phone.desk.folder.glob("7/*.eml")
    copy.unlink()                   # as `keep` does, when it is over 30 days old
    assert phone.step(NO, after=61) is None and phone.step(NO, after=3600) is None and len(phone.runs()) == 1
    phone.keys = phone.new()        # nor after a restart
    assert phone.step(NO) is None and phone.keys.holds(5)
    phone.request()
    phone.step(YES)
    assert len(phone.runs()) == 2 and phone.did[-1] == ("tick", 7, 5)


@pytest.mark.parametrize(("said", "what"), [(NO, "say"), (YES, "tick")])
def test_a_request_that_goes_out_while_it_is_asked_about_does_nothing_twice(phone, monkeypatch, said, what):
    phone.request()
    phone.send(5)
    real = phone.desk.key
    monkeypatch.setattr(phone.desk, "key", lambda text: (phone.keys.asked(7), real(text))[1])
    phone.step(said)
    monkeypatch.setattr(phone.desk, "key", real)
    phone.step(said)                # it is due again, by the request
    assert [d[0] for d in phone.did] == [what] and len(phone.runs()) == 2
    phone.keys.doubt(7)
    phone.step(NO)
    assert [d[0] for d in phone.did] == {"say": ["say"], "tick": ["tick", "untick", "say"]}[what]


def test_a_restart_goes_on_where_it_was(phone):
    phone.request()
    phone.send(5)
    phone.step(NO)
    (phone.desk.folder / "7" / "9.key").write_text("{")
    phone.keys = phone.new()
    assert phone.keys.holds(5) and any("9.key: not read" in x for x in phone.log)
    phone.step(NO, after=60)
    assert len(phone.did) == 1      # said once, over the restart too


def test_a_key_sent_again_while_it_is_asked_about_is_not_lost(phone, monkeypatch):
    phone.request()
    phone.send(5)
    real = phone.desk.key
    monkeypatch.setattr(phone.desk, "key", lambda text: (phone.send(6), real(text))[1])
    phone.step(NO)
    monkeypatch.setattr(phone.desk, "key", real)
    assert not phone.keys.holds(5)
    phone.step(YES)
    assert phone.did[-1] == ("tick", 7, 6)


def test_unset_no_key_is_kept(tmp_path):
    keys = approvals.Keys(approvals.Desk("", tmp_path / "home"))
    assert not keys.took(5, 7, "Single", True, KEY) and not (tmp_path / "home").exists()


def test_the_loop_outlives_a_fault(phone):
    seen = threading.Event()

    def step():
        if phone.log:
            seen.set()
            return None
        raise OSError("disk full")
    phone.keys.step = step
    threading.Thread(target=phone.keys.loop, args=(phone.act,), daemon=True).start()
    deadline = time.monotonic() + 5
    while not phone.log and time.monotonic() < deadline:
        time.sleep(0.01)
    phone.keys.woken.set()
    assert seen.wait(5) and phone.log == ["KEYS: OSError: disk full"]


def test_the_bot_keeps_a_key_and_doubts_after_a_no(line, phone, checker, monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "KEYS", phone.keys)
    assert bot.approval_in(line.account, 5, 7, INFO, snap(tmp_path, file=None, text=KEY)) == {}
    phone.step(YES)
    assert phone.did == [("tick", 7, 5)]
    checker.says(1, "no: it ended at nine\n")
    assert bot.approval_in(line.account, 55, 7, INFO, snap(tmp_path))["X-Delta-Chat-Approval"].startswith("no: ")
    phone.step(NO)
    assert phone.did[1] == ("untick", 7, 5)


def test_a_request_that_goes_out_asks_about_the_key_that_waits(phone, outbox, monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "KEYS", phone.keys)
    phone.keys.loop = lambda act: None      # asked by hand, below
    phone.request()
    phone.send(5)
    assert phone.step(NO) == 60 and phone.step(NO) == 60 and len(phone.runs()) == 1
    outbox({"chat_id": 7, "file": str(put(tmp_path, b"no request", "notes.txt"))})
    assert phone.step(NO) == 60 and len(phone.runs()) == 1      # any other file asks nothing
    outbox({"chat_id": 7, "file": str(put(tmp_path, mail(mid="<9.9@example.org>"), "request.eml"))})
    phone.step(YES)
    assert len(phone.runs()) == 2 and phone.did[-1] == ("tick", 7, 5)


def test_a_reaction_of_the_agents_does_not_go_on_a_key(phone, outbox, monkeypatch):
    monkeypatch.setattr(bot, "KEYS", phone.keys)
    phone.keys.loop = lambda act: None
    phone.send(5)
    assert outbox({"reaction": "\U0001f44d", "msg_id": 5}, {"reaction": "\U0001f44d", "msg_id": 6}) == [
        (6, ("\U0001f44d",))]


def test_what_the_bot_does_in_the_chat(line):
    reacted = []
    line.account.get_message_by_id = lambda mid: types.SimpleNamespace(send_reaction=lambda *r: reacted.append((mid, r)))
    bot.key_act(line.account, "tick", 7, 5, "")
    bot.key_act(line.account, "untick", 7, 5, "")
    bot.key_act(line.account, "say", 7, 5, "Hello.")
    assert reacted == [(5, ("\u2705",)), (5, ())] and line.chat.sent == [{"text": "Hello.", "quoted_msg": 5}]
