"""_run ends the tool's whole process group on a timeout or any other exit."""
from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from sessionphone import seat


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _gone(pid: int, wait: float = 5) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _wait_file(path, wait: float = 10) -> str:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.05)
    raise AssertionError("pid file never written")


def _tool(tmp_path, inherit: bool, own_session: bool = False, ignore_int: bool = False,
          heed_again: bool = False, tell_own: bool = False):
    """A tool that starts a child, writes the child's pid and sleeps. INHERIT: the child holds the tool's
    stdout and stderr. OWN_SESSION: the child is in a session of its own, out of the tool's group.
    IGNORE_INT: the tool ignores SIGINT, and its child after it: only a kill ends them. HEED_AGAIN: once its
    child is started the tool heeds SIGINT again, so a Ctrl-C ends the tool and not the child.
    TELL_OWN: the pid file holds the child's pid, then the tool's own."""
    pidfile = tmp_path / "child.pid"
    out = "" if inherit else ", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"
    out += ", start_new_session=True" if own_session else ""
    own = " + ' ' + str(os.getpid())" if tell_own else ""
    script = tmp_path / "tool.py"
    script.write_text(
        "import signal, subprocess, sys, time, os\n"
        + ("signal.signal(signal.SIGINT, signal.SIG_IGN)\n" if ignore_int else "") +
        f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']{out})\n"
        + ("signal.signal(signal.SIGINT, signal.default_int_handler)\n" if heed_again else "") +
        f"open({str(pidfile)!r} + '.tmp', 'w').write(str(c.pid){own})\n"
        f"os.rename({str(pidfile)!r} + '.tmp', {str(pidfile)!r})\n"
        "time.sleep(60)\n")
    return script, pidfile


def _lines(monkeypatch, pipes=None) -> list:
    """Every lifeline _run starts from here on, as _lifeline gave it: (the watcher, the pipe's write end).
    PIPES, a list, gets every pipe made inside _lifeline: its first is the lifeline's own."""
    made = []
    real, real_pipe = seat._lifeline, os.pipe

    def pipe():
        pipes.append(real_pipe())
        return pipes[-1]

    def lifeline(p):
        with monkeypatch.context() as m:
            if pipes is not None:
                m.setattr(os, "pipe", pipe)
            made.append(real(p))
        return made[-1]

    monkeypatch.setattr(seat, "_lifeline", lifeline)
    return made


def _closed(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


def _kill(pid):
    try:
        os.kill(pid, 9)
    except OSError:
        pass


def _env(tmp_path):
    return {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PATH": os.environ.get("PATH", "")}


def test_a_tool_that_ends_gives_its_exit_and_both_streams(tmp_path):
    argv = [sys.executable, "-c",
            "import sys; print('o'); print('e', file=sys.stderr); sys.exit(3)"]
    r = seat._run(argv, _env(tmp_path), 10)
    assert (r.returncode, r.stdout, r.stderr, r.args) == (3, "o\n", "e\n", argv)


def test_the_tool_reads_an_empty_stdin_in_a_session_of_its_own(tmp_path):
    code = ("import sys, os; print(repr(sys.stdin.read())); "
            "print(os.getsid(0) == os.getpid())")
    # give this process a stdin with something in it, so a tool that inherits it shows
    fed = tmp_path / "fed"
    fed.write_text("typed\n")
    saved = os.dup(0)
    fd = os.open(fed, os.O_RDONLY)
    os.dup2(fd, 0)
    os.close(fd)
    try:
        r = seat._run([sys.executable, "-c", code], _env(tmp_path), 10)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
    assert r.stdout.split() == ["''", "True"]


def _from_the_child(monkeypatch, pidfile) -> dict:
    """_run's timeout counts from when the tool's child is there: under load a slow start would lose a 1 s
    race to the pid file. -> {"pid": the tool's, "at": time.monotonic() then}, filled at the first communicate."""
    real = subprocess.Popen.communicate
    seen = {}

    def communicate(self, *a, **k):
        if not seen:
            _wait_file(pidfile)
            seen.update(pid=self.pid, at=time.monotonic())
        return real(self, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    return seen


@pytest.mark.parametrize("inherit", [False, True])
def test_a_timeout_ends_the_tool_and_its_child(tmp_path, monkeypatch, inherit):
    """INHERIT: the child holds the tool's stdout and stderr. It goes with the tool all the same.
    A timeout sends the group its kill alone: no interrupt first, no tidy time."""
    script, pidfile = _tool(tmp_path, inherit)
    seen = _from_the_child(monkeypatch, pidfile)
    sent = _signals(monkeypatch)
    made = _lines(monkeypatch)
    pids = []
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            seat._run([sys.executable, str(script)], _env(tmp_path), 1)
        took = time.monotonic() - seen["at"]
        pids = [seen["pid"], int(pidfile.read_text())]
        assert 1 <= took < 6, took
        assert _gone(pids[0]) and _gone(pids[1])
        (watcher, w), = made
        assert sent == [(pids[0], signal.SIGKILL), (watcher.pid, signal.SIGKILL)]
        assert watcher.returncode == -signal.SIGKILL and _closed(w)      # the lifeline is let go on this way out too
    finally:
        for pid in pids:
            _kill(pid)


def test_a_child_that_got_away_holding_the_pipes_does_not_hold_the_timeout(tmp_path, monkeypatch):
    """The child is in a session of its own, so the group's end leaves it, and it holds the tool's stdout and
    stderr. The tool's exit is taken without reading them: reading waited GROUP_END_S more."""
    script, pidfile = _tool(tmp_path, True, own_session=True)
    seen = _from_the_child(monkeypatch, pidfile)
    monkeypatch.setattr(seat, "GROUP_END_S", 10)
    pids = []
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            seat._run([sys.executable, str(script)], _env(tmp_path), 1)
        took = time.monotonic() - seen["at"]
        pids = [seen["pid"], int(pidfile.read_text())]
        assert 1 <= took < 6, took
        assert _gone(pids[0])
        assert _alive(pids[1])          # still there, holding the pipes: the wait was not for it
    finally:
        for pid in pids:
            _kill(pid)


def test_the_tool_gets_the_environment_it_is_given_and_no_other(tmp_path, monkeypatch):
    monkeypatch.setenv("SEAT_RUN_ROW_MINE", "the caller's own")
    code = "import os; print(os.environ.get('HOME')); print(os.environ.get('SEAT_RUN_ROW_MINE'))"
    r = seat._run([sys.executable, "-c", code], _env(tmp_path), 10)
    assert r.stdout.split("\n") == [str(tmp_path), "None", ""]


def _leaves_by(monkeypatch, pidfile, way) -> dict:
    """_run's wait is left by WAY, raised once the tool's child is there.
    -> {"pid": the tool's, "at": time.monotonic() at the raise}."""
    seen = {}

    def communicate(self, *a, **k):
        _wait_file(pidfile)
        seen.update(pid=self.pid, at=time.monotonic())
        raise way

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)
    return seen


def _signals(monkeypatch) -> list:
    """Every signal asked of a group from here on, each still sent."""
    sent = []
    real = os.killpg

    def killpg(pid, sig):
        sent.append((pid, sig))
        return real(pid, sig)

    monkeypatch.setattr(os, "killpg", killpg)
    return sent


@pytest.mark.parametrize("way, signals", [
    (KeyboardInterrupt, [signal.SIGINT, signal.SIGKILL]),
    (SystemExit, [signal.SIGKILL]),
])
def test_any_other_way_out_ends_the_group_and_goes_on(tmp_path, monkeypatch, way, signals):
    """The tool and its child ignore SIGINT, so only the group's kill ends them. A Ctrl-C is passed on first,
    with the constant's quarter second; no other way out is."""
    script, pidfile = _tool(tmp_path, False, ignore_int=True)
    seen = _leaves_by(monkeypatch, pidfile, way)
    sent = _signals(monkeypatch)
    made = _lines(monkeypatch)
    pids = []
    try:
        with pytest.raises(way):
            seat._run([sys.executable, str(script)], _env(tmp_path), 30)
        took = time.monotonic() - seen["at"]
        pids = [seen["pid"], int(pidfile.read_text())]
        (watcher, w), = made
        assert sent == [(pids[0], s) for s in signals] + [(watcher.pid, signal.SIGKILL)]
        assert watcher.returncode == -signal.SIGKILL and _closed(w)
        assert _gone(pids[0])
        assert _gone(pids[1])
        if way is KeyboardInterrupt:
            assert 0.25 <= took < 1.25, took
    finally:
        for pid in pids:
            _kill(pid)


def _tidy_tool(tmp_path):
    """A tool and its child that each tidy when interrupted: the child writes child.tidied at once, the tool
    tool.tidied after 0.3 s. The child's pid is written once both are where a SIGINT finds their `finally`.
    Each takes Python's own SIGINT handler first: a run started in the background of a shell with no job
    control has SIGINT ignored, and Python keeps what it was given."""
    pidfile = tmp_path / "child.pid"
    ready = tmp_path / "child.ready"
    child = ("import signal, time\n"
             "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
             "try:\n"
             f"    open({str(ready)!r}, 'w').write('1')\n"
             "    time.sleep(60)\n"
             "finally:\n"
             f"    open({str(tmp_path / 'child.tidied')!r}, 'w').write('tidied')\n")
    script = tmp_path / "tool.py"
    script.write_text(
        "import signal, subprocess, sys, time, os\n"
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        "try:\n"
        f"    c = subprocess.Popen([sys.executable, '-c', {child!r}],\n"
        "                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"    while not os.path.exists({str(ready)!r}):\n"
        "        time.sleep(0.02)\n"
        f"    open({str(pidfile)!r} + '.tmp', 'w').write(str(c.pid))\n"
        f"    os.rename({str(pidfile)!r} + '.tmp', {str(pidfile)!r})\n"
        "    time.sleep(60)\n"
        "finally:\n"
        "    time.sleep(0.3)\n"
        f"    open({str(tmp_path / 'tool.tidied')!r}, 'w').write('tidied')\n")
    return script, pidfile


def test_a_ctrl_c_reaches_the_tool_and_its_child_which_tidy_before_the_end(tmp_path, monkeypatch):
    """The tool is in a session of its own: the terminal's Ctrl-C does not reach it, so _run passes it on.
    Two seconds here, for a loaded host: the tool's own tidying takes 0.3 s of them."""
    script, pidfile = _tidy_tool(tmp_path)
    seen = _leaves_by(monkeypatch, pidfile, KeyboardInterrupt)
    monkeypatch.setattr(seat, "INTERRUPT_S", 2)
    pids = []
    try:
        with pytest.raises(KeyboardInterrupt):
            seat._run([sys.executable, str(script)], _env(tmp_path), 30)
        pids = [seen["pid"], int(pidfile.read_text())]
        assert (tmp_path / "tool.tidied").exists()
        assert (tmp_path / "child.tidied").exists()
        assert _gone(pids[0])
        assert _gone(pids[1])
    finally:
        for pid in pids:
            _kill(pid)


def test_a_child_that_ignores_the_ctrl_c_goes_with_the_group_all_the_same(tmp_path, monkeypatch):
    """The tool ends at the Ctrl-C passed on; its child ignores it. The tidy time does not wait for the tool:
    a tool waited for could not have its group ended, and this child would live."""
    script, pidfile = _tool(tmp_path, False, ignore_int=True, heed_again=True)
    seen = _leaves_by(monkeypatch, pidfile, KeyboardInterrupt)
    pids = []
    try:
        with pytest.raises(KeyboardInterrupt):
            seat._run([sys.executable, str(script)], _env(tmp_path), 30)
        pids = [seen["pid"], int(pidfile.read_text())]
        assert _gone(pids[0])
        assert _gone(pids[1])
    finally:
        for pid in pids:
            _kill(pid)


def test_a_second_ctrl_c_in_the_tidy_time_still_ends_the_group(tmp_path, monkeypatch):
    script, pidfile = _tool(tmp_path, False, ignore_int=True)
    seen = _leaves_by(monkeypatch, pidfile, KeyboardInterrupt)

    def again(p):
        raise KeyboardInterrupt("the second")

    monkeypatch.setattr(seat, "_pass_interrupt", again)
    pids = []
    try:
        with pytest.raises(KeyboardInterrupt, match="the second"):
            seat._run([sys.executable, str(script)], _env(tmp_path), 30)
        pids = [seen["pid"], int(pidfile.read_text())]
        assert _gone(pids[0])
        assert _gone(pids[1])
    finally:
        for pid in pids:
            _kill(pid)


def test_pass_interrupt_leaves_a_tool_already_waited_for_alone(monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.communicate()
    asked = []
    monkeypatch.setattr(os, "killpg", lambda *a: asked.append(a))
    monkeypatch.setattr(seat, "INTERRUPT_S", 5)
    t0 = time.monotonic()
    seat._pass_interrupt(p)
    assert asked == []
    assert time.monotonic() - t0 < 2            # and no tidy time is given


@pytest.mark.parametrize("refusal", [ProcessLookupError, PermissionError])
def test_pass_interrupt_passes_a_refusal_over_with_no_wait(monkeypatch, refusal):
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    asked = []

    def deny(*a):
        asked.append(a)
        raise refusal

    try:
        monkeypatch.setattr(os, "killpg", deny)
        monkeypatch.setattr(seat, "INTERRUPT_S", 5)
        t0 = time.monotonic()
        seat._pass_interrupt(q)
        assert time.monotonic() - t0 < 2
        assert asked == [(q.pid, signal.SIGINT)]
    finally:
        q.kill()
        q.communicate()


def test_a_tool_that_cannot_be_started_raises_oserror(tmp_path):
    with pytest.raises(OSError):
        seat._run([str(tmp_path / "nope")], _env(tmp_path), 5)


def _caller(tmp_path):
    """A process that runs seat._run on a tool that hangs with a child, for a minute. It leads a session of its
    own, and so a group, as a launchd job does and a terminal's foreground job. It takes the default SIGHUP
    and Python's SIGINT handler itself: nohup and a backgrounding shell hand them down ignored.
    -> the caller's Popen, once the tool's child is there, and [the tool's pid, its child's]."""
    script, pidfile = _tool(tmp_path, False, tell_own=True)
    code = ("import signal, sys\n"
            "signal.signal(signal.SIGHUP, signal.SIG_DFL)\n"
            "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
            "from sessionphone import seat\n"
            f"seat._run([sys.executable, {str(script)!r}], {_env(tmp_path)!r}, 60)\n")
    c = subprocess.Popen([sys.executable, "-c", code], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child, tool = (int(x) for x in _wait_file(pidfile).split())
    return c, [tool, child]


@pytest.mark.parametrize("death", ["SIGKILL", "SIGTERM", "SIGHUP to its group", "SIGTERM, then SIGKILL to its group"])
def test_the_tool_and_its_child_end_when_the_caller_dies(tmp_path, death):
    """The tool is out of its caller's group, so what ends the caller does not reach it: the lifeline does.
    SIGHUP to the group is a closing terminal's; SIGTERM and then the group's kill is how launchd ends a job."""
    c, pids = _caller(tmp_path)
    try:
        if death == "SIGHUP to its group":
            os.killpg(c.pid, signal.SIGHUP)
        else:
            c.send_signal(getattr(signal, death.split(",")[0]))
        c.wait(timeout=10)
        if death.endswith("SIGKILL to its group"):
            try:
                os.killpg(c.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass                    # nobody is left in it: the tool was never there
        assert _gone(pids[0])
        assert _gone(pids[1])
    finally:
        c.kill()
        for pid in pids:
            _kill(pid)


def test_a_call_that_returns_ends_its_watcher_first_and_kills_nothing(tmp_path, monkeypatch):
    """The tool ends at once and leaves a child in its group. The watcher is ended before the pipe is let go,
    so the pipe's close kills nothing and the child lives on."""
    left_pid = tmp_path / "left.pid"
    code = ("import subprocess, sys\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL,\n"
            "                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            f"open({str(left_pid)!r}, 'w').write(str(c.pid))\n")
    pipes, order = [], []
    made = _lines(monkeypatch, pipes)
    real_killpg, real_close = os.killpg, os.close

    def killpg(pid, sig):
        if made:
            order.append(("killpg", pid, sig))
        return real_killpg(pid, sig)

    def close(fd):
        if made:
            order.append(("close", fd))
        return real_close(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "killpg", killpg)
        m.setattr(os, "close", close)
        r = seat._run([sys.executable, "-c", code], _env(tmp_path), 10)
    left = int(left_pid.read_text())
    try:
        assert r.returncode == 0
        (watcher, w), = made
        assert watcher.returncode == -signal.SIGKILL          # it was still waiting, and was ended by the call
        assert order.index(("killpg", watcher.pid, signal.SIGKILL)) < order.index(("close", w))
        rd, wr = pipes[0]
        assert wr == w and _closed(w) and _closed(rd)
        time.sleep(0.5)
        assert _alive(left)
    finally:
        _kill(left)


def test_a_tool_still_runs_when_no_watcher_can_be_started(tmp_path, monkeypatch):
    """And the pipe made for the watcher is closed at both ends."""
    pipes = []
    monkeypatch.setattr(seat, "WATCHER", (str(tmp_path / "no-such-watcher"),))
    made = _lines(monkeypatch, pipes)
    r = seat._run([sys.executable, "-c", "print('ran')"], _env(tmp_path), 10)
    assert (r.returncode, r.stdout) == (0, "ran\n")
    assert made == [None]
    rd, wr = pipes[0]
    assert _closed(rd) and _closed(wr)


def test_a_tool_still_runs_when_no_pipe_can_be_made(tmp_path, monkeypatch):
    """This process is out of descriptors: the call goes on without a watcher."""
    real, made = seat._lifeline, []

    def refuse():
        raise OSError(errno.EMFILE, "Too many open files")

    def lifeline(p):
        with monkeypatch.context() as m:        # inside _lifeline alone: Popen makes pipes too
            m.setattr(os, "pipe", refuse)
            made.append(real(p))
        return made[-1]

    monkeypatch.setattr(seat, "_lifeline", lifeline)
    r = seat._run([sys.executable, "-c", "print('ran')"], _env(tmp_path), 10)
    assert (r.returncode, r.stdout) == (0, "ran\n")
    assert made == [None]


def test_the_watcher_needs_nothing_on_the_callers_path(monkeypatch):
    """The caller's PATH has no /bin; the pipe's close ends the tool's group all the same."""
    monkeypatch.setenv("PATH", "/nonexistent")
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        watcher, w = seat._lifeline(q)
        os.close(w)
        assert watcher.wait(timeout=10) == 0
        assert q.wait(timeout=10) == -signal.SIGKILL
    finally:
        q.kill()
        q.wait()


def test_a_watcher_whose_cat_fails_kills_nothing(tmp_path):
    """Its stdin is a directory, which `cat` cannot read: the pipe has not closed, so the group lives."""
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        r = subprocess.run([*seat.WATCHER, str(q.pid)], stdin=fd, stderr=subprocess.DEVNULL, timeout=10, check=False)
        assert r.returncode != 0
        time.sleep(0.2)
        assert q.poll() is None
    finally:
        os.close(fd)
        q.kill()
        q.wait()


@pytest.mark.parametrize("refusal", [ProcessLookupError, PermissionError])
def test_let_go_never_raises_and_closes_the_pipe(monkeypatch, refusal):
    """The watcher's kill is refused, so the watcher lives and the wait for it is bounded; the pipe is closed all
    the same, and the watcher then does its work: the tool's group is ended."""
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    line = seat._lifeline(q)
    watcher, w = line
    asked = []

    def deny(*a):
        asked.append(a)
        raise refusal

    raised = []

    def let_go():
        try:
            seat._let_go(line)
        except BaseException as e:      # noqa: BLE001 - the row asks that nothing gets out
            raised.append(e)

    try:
        with monkeypatch.context() as m:
            m.setattr(os, "killpg", deny)
            m.setattr(seat, "GROUP_END_S", 0.2)
            t = threading.Thread(target=let_go, daemon=True)     # a wait with no bound would hang the row: join it
            t.start()
            t.join(5)
            assert not t.is_alive()
        assert raised == []
        assert asked == [(watcher.pid, signal.SIGKILL)]
        assert _closed(w)
        assert q.wait(timeout=10) == -signal.SIGKILL          # by the watcher, at the pipe's close
        assert watcher.wait(timeout=10) == 0
    finally:
        q.kill()
        q.wait()
        watcher.kill()
        watcher.wait()


def test_let_go_never_raises_when_the_wait_or_the_close_does(monkeypatch):
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    watcher, w = seat._lifeline(q)
    real_close = os.close
    closes = []

    def wait(self, timeout=None):
        raise OSError("wait refused")

    def close(fd):
        closes.append(fd)
        raise OSError("close refused")

    try:
        with monkeypatch.context() as m:
            m.setattr(subprocess.Popen, "wait", wait)
            m.setattr(os, "close", close)
            seat._let_go((watcher, w))
        assert closes == [w]
        seat._let_go(None)
    finally:
        watcher.kill()          # if _let_go did not end it, it waits on the pipe for good
        watcher.wait()
        real_close(w)
        q.kill()
        q.wait()


def test_end_group_passes_over_a_stream_that_is_no_pipe():
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    seat._end_group(q)
    assert q.returncode == -signal.SIGKILL and q.stdout is None and q.stderr.closed


def test_end_group_leaves_a_tool_already_waited_for_alone(monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.communicate()
    asked = []
    monkeypatch.setattr(os, "killpg", lambda *a: asked.append(a))
    seat._end_group(p)
    assert asked == []


@pytest.mark.parametrize("refusal", [ProcessLookupError, PermissionError])
def test_end_group_never_raises(monkeypatch, refusal):
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    asked = []

    def deny(*a):
        asked.append(a)
        raise refusal

    try:
        monkeypatch.setattr(os, "killpg", deny)
        monkeypatch.setattr(seat, "GROUP_END_S", 0.2)
        t0 = time.monotonic()
        seat._end_group(q)
        assert time.monotonic() - t0 < 5        # the tool lives on (killpg was refused): the wait is bounded
        assert asked == [(q.pid, signal.SIGKILL)]
        assert q.stdout.closed and q.stderr.closed
    finally:
        q.kill()
        q.wait()


def test_end_group_waits_two_seconds_for_a_tool_that_lives(monkeypatch):
    """The constant itself: no other row holds its 2."""
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)

    def deny(*a):
        raise PermissionError

    try:
        monkeypatch.setattr(os, "killpg", deny)
        t0 = time.monotonic()
        seat._end_group(q)
        assert 1.5 <= time.monotonic() - t0 < 4
    finally:
        q.kill()
        q.wait()


class _NoClose:
    def close(self):
        raise OSError("close refused")


def test_end_group_never_raises_when_the_wait_or_a_close_does(monkeypatch):
    q = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"],
                         start_new_session=True, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    out, err = q.stdout, q.stderr
    waits = []

    def wait(self, timeout=None):
        waits.append(timeout)
        raise OSError("wait refused")

    try:
        with monkeypatch.context() as m:
            m.setattr(subprocess.Popen, "wait", wait)
            q.stdout = _NoClose()
            seat._end_group(q)
            assert waits == [seat.GROUP_END_S]
            assert err.closed                   # the first close's refusal did not stop the second
    finally:
        q.stdout = out
        q.kill()
        q.wait()
        out.close()
