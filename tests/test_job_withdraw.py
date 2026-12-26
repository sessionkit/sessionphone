"""A job no bot took in time is withdrawn, never sent later (sessionphone.jobs).

The bot holds a lock on a job while it works on it (take); a tool that gives up
removes it only when that lock is free (withdraw), so NOT TAKEN is never false.
"""
import fcntl
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from sessionphone import jobs

BIN = Path(__file__).resolve().parent.parent / "bin"


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    for name in ("home", "tmp"):
        (tmp_path / name).mkdir()
    for k in list(os.environ):
        if k.startswith(("DC_", "PIP_CHAT_", "SESSIONPHONE_", "SESSIONMAIL_", "SESSIONKIT_")):
            monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))


def job(tmp_path, name="1.json", text='{"text": "héllo"}'):
    out = tmp_path / "outbox"
    out.mkdir(exist_ok=True)
    f = out / name
    f.write_text(text, encoding="utf-8")
    return f


def test_take_gives_the_text(tmp_path):
    taken = jobs.take(job(tmp_path))
    with taken:
        assert taken.read() == '{"text": "héllo"}'


def test_take_of_a_missing_file_is_none(tmp_path):
    assert jobs.take(tmp_path / "no.json") is None


def test_take_is_none_while_another_holds_the_lock(tmp_path):
    f = job(tmp_path)
    with open(f) as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert jobs.take(f) is None
    with jobs.take(f) as taken:     # free again
        assert taken


def test_take_is_none_for_a_file_unlinked_after_the_open(tmp_path, monkeypatch):
    f = job(tmp_path)
    real, fds = fcntl.flock, []

    def unlink_first(fd, how):
        fds.append(fd)
        f.unlink()
        real(fd, how)
    monkeypatch.setattr(jobs.fcntl, "flock", unlink_first)
    assert jobs.take(f) is None
    with pytest.raises(OSError):    # and it closed what it opened
        os.fstat(fds[0])


def test_withdraw_gone(tmp_path):
    assert jobs.withdraw(tmp_path / "no.json") == "gone"


def test_withdraw_gone_when_the_bot_finishes_after_the_open(tmp_path, monkeypatch):
    f = job(tmp_path)
    real = fcntl.flock

    def unlink_first(fd, how):
        f.unlink()
        real(fd, how)
    monkeypatch.setattr(jobs.fcntl, "flock", unlink_first)
    assert jobs.withdraw(f) == "gone"


def test_withdraw_working(tmp_path):
    f = job(tmp_path)
    with jobs.take(f):
        assert jobs.withdraw(f) == "working"
        assert f.exists()


def test_withdraw_old_leaves_the_file(tmp_path):
    f = job(tmp_path)
    stamp = jobs.write_stamp(f.parent)          # this process's pid: alive
    rec = json.loads(stamp.read_text())
    assert rec.pop(jobs.LOCKS) is True
    stamp.write_text(json.dumps(rec))
    assert jobs.withdraw(f) == "old"
    assert f.exists()


def test_an_old_bot_that_is_dead_keeps_nothing(tmp_path):
    f = job(tmp_path)
    child = subprocess.Popen(["true"])
    child.wait()                                # its pid is nobody's now
    stamp = jobs.write_stamp(f.parent, pid=child.pid)
    stamp.write_text(json.dumps({k: v for k, v in json.loads(stamp.read_text()).items() if k != jobs.LOCKS}))
    assert jobs.withdraw(f) == "withdrawn"


def test_withdraw_with_no_bot_removes_the_file(tmp_path):
    f = job(tmp_path)
    assert jobs.withdraw(f) == "withdrawn"
    assert not f.exists()


def test_withdraw_beside_a_live_bot_removes_the_file_and_names_the_bot(tmp_path):
    f = job(tmp_path)
    jobs.write_stamp(f.parent)
    assert jobs.withdraw(f) == f"busy {os.getpid()}"
    assert not f.exists()


def test_main_prints_the_word_and_says_why_on_a_fault(tmp_path, capsys):
    f = job(tmp_path)
    assert jobs.main(["withdraw", str(f)]) == 0
    assert capsys.readouterr().out == "withdrawn\n"
    assert jobs.main(["withdraw", str(f.parent)]) == 2     # a directory cannot be opened
    assert "could not withdraw" in capsys.readouterr().err


def race(f):
    """The bot takes F while its writer withdraws it. -> (the bot got it, the word)."""
    go, got, word = threading.Barrier(2), [], []

    def bot():
        go.wait()
        taken = jobs.take(f)
        got.append(taken is not None)
        if taken is not None:       # as main(): work, unlink, then close
            taken.read()
            f.unlink(missing_ok=True)
            taken.close()

    def writer():
        go.wait()
        word.append(jobs.withdraw(f))
    threads = [threading.Thread(target=t) for t in (bot, writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return got[0], word[0]


def test_bot_and_writer_never_both_and_never_neither(tmp_path):
    for n in range(200):
        f = job(tmp_path, f"{n}.json")
        got, word = race(f)
        assert got != (word == "withdrawn"), (n, got, word)
        assert not f.exists()


def say(root, tool="dc-say", words="hello", **env):
    lst = root / "channels.txt"
    lst.write_text("thirteen  chat:13\n")
    lst.chmod(0o600)
    env = dict(os.environ, DC_ROOT=str(root), DC_AGENT="ada", DC_TAKEN_WAIT="1", **env)
    return subprocess.run([str(BIN / tool), "13", words], env=env, capture_output=True,
                          text=True, timeout=30, check=False)


def test_no_bot_withdraws_the_job(tmp_path):
    r = say(tmp_path)
    assert r.returncode == 3, r.stderr
    assert "NOT TAKEN" in r.stderr and "withdrawn" in r.stderr
    assert "set DC_ROOT" in r.stderr
    assert not list((tmp_path / "outbox").glob("*.json"))


def test_a_bot_too_busy_to_take_the_job_is_not_called_a_wrong_root(tmp_path):
    (tmp_path / "outbox").mkdir()
    jobs.write_stamp(tmp_path / "outbox")       # this process: alive, and it takes nothing
    r = say(tmp_path)
    assert r.returncode == 3, r.stderr
    assert "NOT TAKEN" in r.stderr and f"(pid {os.getpid()}) was busy" in r.stderr
    assert "DC_ROOT" not in r.stderr
    assert not list((tmp_path / "outbox").glob("*.json"))


def busy_bot(root, hold, **env):
    """Run dc-say against a bot that takes the job and works on it for HOLD
    seconds, or until the tool has returned if HOLD is None."""
    out = root / "outbox"
    out.mkdir()
    jobs.write_stamp(out)
    stop, done, took = threading.Event(), threading.Event(), []

    def bot():
        while not stop.is_set():
            for f in out.glob("*.json"):
                taken = jobs.take(f)
                if taken is None:
                    continue
                took.append(f)
                ack = Path(json.loads(taken.read())["ack"])
                done.wait(hold)
                ack.write_text(json.dumps({"ok": True, "detail": "sent"}))
                f.unlink()
                taken.close()
            stop.wait(0.05)
    t = threading.Thread(target=bot)
    t.start()
    try:
        r = say(root, **env)
    finally:
        done.set()
        stop.set()
        t.join()
    assert len(took) == 1
    return r


def test_a_busy_bot_is_waited_for(tmp_path):
    r = busy_bot(tmp_path, 3)
    assert r.returncode == 0, r.stderr
    assert "NOT TAKEN" not in r.stderr and "dc-say: sent" in r.stdout


@pytest.mark.parametrize("tool", ["dc-say", "dc-send-file"])      # its own wait, and dc_job's
def test_a_bot_still_at_work_after_the_work_wait_is_not_confirmed(tmp_path, tool):
    r = busy_bot(tmp_path, None, tool=tool, words=str(BIN / tool), DC_WORK_WAIT="1")
    assert r.returncode == 4, r.stderr
    assert "NOT CONFIRMED" in r.stderr and "NOT TAKEN" not in r.stderr
