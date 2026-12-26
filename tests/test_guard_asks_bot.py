"""The live-call guard asks the bot which calls are open.

The bot keeps one call-live.json for all its calls, so a call can be open with
no file, and a restart ends every open call. No real bot and no ps here:
pidfile.started is a stand-in, and the bot's side is a thread serving a real
unix socket in a short folder (a socket's path may be 104 signs at most).
"""
import json
import os
import pathlib
import shutil
import socket
import tempfile
import threading
import time

import pytest

from sessionphone import service

START = 1_000_000.0
DEFAULT = {"ok": True, "agent": "claude", "profile": "public", "calls": [5], "sounds": True}


class Bot:
    """Serves PATH. SAY is the answer: a dict or bytes (sent as one line), or
    "close", "hang" or "dribble". `asked` has one entry per connection."""

    def __init__(self, path: pathlib.Path, say=DEFAULT):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.say, self.asked = path, say, []
        self.stop = threading.Event()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(str(path))
        self.sock.listen()
        self.sock.settimeout(0.05)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            with conn:
                try:
                    self._one(conn)
                except OSError:
                    pass        # the asker hung up

    def _one(self, conn):
        if self.say == "close":
            self.asked.append(b"")
            return
        conn.settimeout(3)
        self.asked.append(conn.makefile("rb").readline())
        if self.say == "hang":
            self.stop.wait(3)       # bounded, so a guard with no limit fails instead of hanging
        elif self.say == "dribble":
            end = time.monotonic() + 3
            while time.monotonic() < end and not self.stop.wait(0.05):
                conn.sendall(b" ")
        else:
            line = self.say if isinstance(self.say, bytes) else json.dumps(self.say).encode()
            conn.sendall(line + b"\n")

    def close(self):
        self.stop.set()
        self.thread.join(timeout=10)
        self.sock.close()


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A short folder of this test's own: HOME and the bot's root."""
    short = pathlib.Path(tempfile.mkdtemp(prefix="ga-"))
    for k in [k for k in os.environ if k.startswith(("DC_", "PIP_CHAT_"))]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(short))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(service.pidfile, "started", lambda *a, **k: (START, ""))
    yield short
    shutil.rmtree(short, ignore_errors=True)


@pytest.fixture
def env(home):
    return {"DC_ROOT": str(home)}


@pytest.fixture
def serve(home):
    bots = []

    def make(say=DEFAULT, path=None):
        bots.append(Bot(path or home / "call-mouth.sock", say))
        return bots[-1]

    yield make
    for b in bots:
        b.close()


def answer(calls, silent=None, profile="public"):
    d = {"ok": True, "agent": "claude", "profile": profile, "calls": calls, "sounds": True}
    if silent is not None:
        d["silent"] = silent
    return d


def live_file(home, since):
    (home / "call-live.json").write_text(json.dumps(
        {"call_id": 7, "chat_id": 12, "since": since, "caller": "owner@phone.example.org"}))


def test_a_silent_call_with_no_file_is_open(home, env, serve):
    bot = serve(answer([], {"62": 6240}))
    call = service.live_call(env)
    path = str(home / "call-mouth.sock")
    assert call == {"call_id": 62, "agent": "claude", "profile": "public", "path": path,
                    "more": 0, "silent_s": 6240}
    assert service._call_line(call) == (
        f"call 62, open on claude/public, nothing heard from the caller for 104 min ({path})")
    assert bot.asked == [b'{"probe": true}\n']


def test_a_bot_of_today_sends_no_silent(home, env, serve):
    serve(answer([7], profile=""))
    call = service.live_call(env)
    assert "silent_s" not in call
    assert service._call_line(call) == f"call 7, open on claude ({home / 'call-mouth.sock'})"


def test_no_open_call_is_none(env, serve):
    bot = serve(answer([], {}))
    assert service.live_call(env) is None
    assert len(bot.asked) == 1


def test_a_file_that_names_a_call_is_the_answer(home, env, serve):
    bot = serve()
    live_file(home, START + 10)
    call = service.live_call(env)
    assert call["call_id"] == 7 and call["path"] == str(home / "call-live.json")
    assert service._call_line(call).startswith("call msg 7 - chat 12 with owner@phone.example.org, up ")
    assert bot.asked == []


def test_a_file_older_than_the_bot_asks_it(home, env, serve):
    serve(answer([9]))
    live_file(home, START - 60)
    assert service.live_call(env)["call_id"] == 9


def test_an_unreadable_file_is_the_answer(home, env, serve):
    bot = serve()
    (home / "call-live.json").write_text('{"call_id": 7, "chat')
    assert "unreadable" in service.live_call(env)
    assert bot.asked == []


@pytest.mark.parametrize("say", ["hang", "dribble"])
def test_a_bot_that_does_not_answer_is_cut_off(home, env, serve, monkeypatch, say):
    monkeypatch.setattr(service, "PROBE_S", 0.3)
    serve(say)
    t0 = time.monotonic()
    call = service.live_call(env)
    assert time.monotonic() - t0 < service.PROBE_S + 1
    path = str(home / "call-mouth.sock")
    assert call == {"path": path, "unanswered": "no answer within 0.3 s"}
    assert service._call_line(call) == (
        "the bot runs but did not say which calls are open "
        f"(no answer within 0.3 s; {path}); a call may be open")


@pytest.mark.parametrize("say", [
    "close", b"nonsense", b"[]", {"ok": False}, {"ok": False, "calls": []}, {"ok": 1, "calls": []},
    {"ok": True}, {"ok": True, "calls": "x"}, {"ok": True, "calls": ["1"]},
    {"ok": True, "calls": [1], "silent": []}, {"ok": True, "calls": [], "silent": {"x": 1}},
    {"ok": True, "calls": [], "silent": {"1": "long"}}, b'{"ok": true, "calls": [], "silent": {"1": NaN}}',
])
def test_an_answer_that_cannot_be_read_refuses(home, env, serve, say):
    serve(say)
    call = service.live_call(env)
    assert set(call) == {"path", "unanswered"} and call["unanswered"]
    assert call["path"] == str(home / "call-mouth.sock")


def test_another_error_connecting_refuses(env, serve, monkeypatch):
    serve()

    def denied(self, address):
        raise PermissionError("not allowed")

    monkeypatch.setattr(socket.socket, "connect", denied)
    assert service.live_call(env)["unanswered"] == "PermissionError: not allowed"


def test_with_no_running_bot_the_socket_is_not_touched(env, serve, monkeypatch):
    bot = serve()
    monkeypatch.setattr(service.pidfile, "started", lambda *a, **k: (None, "why"))
    assert service.live_call(env) is None
    assert bot.asked == []


def test_no_socket_or_one_nobody_serves_is_none(home, env):
    assert service.live_call(env) is None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(home / "call-mouth.sock"))
    s.close()
    os.utime(home / "call-mouth.sock", (START - 60, START - 60))     # an earlier bot left it
    assert service.live_call(env) is None


def test_a_bot_that_hangs_with_a_full_queue_refuses(home, env):
    """The kernel refuses a connection to a full queue, as it does when nobody
    serves. This socket is younger than the bot, so it is the bot's own."""
    waiting = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.bind(str(home / "call-mouth.sock"))
        s.listen(1)
        try:
            for _ in range(200):
                waiting.append(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
                waiting[-1].setblocking(False)
                waiting[-1].connect(str(home / "call-mouth.sock"))
            pytest.fail("the queue never filled")
        except OSError:
            pass
        call = service.live_call(env)
        for w in waiting:
            w.close()
    assert call["path"] == str(home / "call-mouth.sock") and call["unanswered"]


def test_no_socket_at_a_path_too_long_to_connect_to_is_none(home):
    assert service.live_call({"DC_ROOT": str(home / ("r" * 120))}) is None


@pytest.mark.parametrize("calls, silent, n, more", [
    ([3, 8], {"12": 400}, 8, 2),
    ([], {"3": 900, "12": 400}, 12, 1),
    ([3, 8], {"8": 400}, 8, 1),
])
def test_which_call_is_named_and_how_many_more(home, env, serve, calls, silent, n, more):
    serve(answer(calls, silent))
    call = service.live_call(env)
    assert (call["call_id"], call["more"]) == (n, more)
    assert service._call_line(call).endswith(f", and {more} more ({home / 'call-mouth.sock'})")


@pytest.mark.parametrize("given", ["profile", "sock"])
def test_the_socket_is_the_jobs_not_this_shells(home, serve, monkeypatch, given):
    decoy = serve(answer([1]), home / "shell.sock")
    monkeypatch.setenv("DC_MOUTH_SOCK", str(decoy.path))
    monkeypatch.setenv("DC_ROOT", str(home / "shell"))
    monkeypatch.setenv("DC_PROFILE", "shell")
    if given == "profile":
        env, path = {"DC_ROOT": str(home), "DC_PROFILE": "pub"}, home / "pub" / "call-mouth.sock"
    else:
        env, path = {"DC_ROOT": str(home), "DC_MOUTH_SOCK": "~/m.sock"}, home / "m.sock"
    serve(answer([4]), path)
    call = service.live_call(env)
    assert (call["call_id"], call["path"]) == (4, str(path))
    assert decoy.asked == []


@pytest.mark.parametrize("say, words", [
    (answer([], {"62": 6240}), "call 62, open on claude/public"),
    ("hang", "did not say which calls are open"),
])
def test_the_guard_refuses_and_force_asks_nobody(env, serve, monkeypatch, say, words):
    monkeypatch.setattr(service, "PROBE_S", 0.3)
    bot = serve(say)
    service.check_no_live_call([], env, force=True)
    assert bot.asked == []
    with pytest.raises(service.CallLive, match=words):
        service.check_no_live_call([], env)
