"""`bot run` execs the bot with PYTHONSAFEPATH=1.

The bot is `python -m sessionphone.bridge.bot NAME`, and its launchd job
stands in the bot's root. With -m python puts the folder it stands in first
on its import path: a `sessionphone` folder left in a root would be the next
start's code, before anything that makes a start clean. A bot that was turned
once would stay turned through every restart (demo slice 2, row P).

So service.exec_bot hands the exec an environment with PYTHONSAFEPATH=1
(service.bot_environ). The command line is not touched: ps, pidfile.py and
dc-live read its shape. The last rows run a real python both ways.
"""
import os
import subprocess
import sys

import pytest

from sessionphone import service

LINK = "/venv/libexec/session-phone"


@pytest.mark.parametrize("python", [LINK, "/venv/bin/python"], ids=["libexec", "plain"])
@pytest.mark.parametrize("before", [None, "", "1"], ids=["unset", "empty", "set"])
def test_bot_run_execs_the_bot_with_the_safe_path(monkeypatch, before, python):
    monkeypatch.setenv("PYTHONSAFEPATH", "x")       # so monkeypatch puts back whatever was there
    if before is None:
        monkeypatch.delenv("PYTHONSAFEPATH")
    else:
        monkeypatch.setenv("PYTHONSAFEPATH", before)
    monkeypatch.setenv("DC_SOMETHING_OF_THE_JOBS", "carried")
    monkeypatch.setattr(service, "named_python", lambda *a, **k: python)
    monkeypatch.setattr(service.os, "execv", lambda *a: pytest.fail(f"execv, which takes no environment: {a}"))
    seen = []
    service.exec_bot("ada", execve=lambda python, argv, env: seen.append((python, argv, dict(env))))
    [(got, argv, env)] = seen
    PY = python
    assert (got, argv) == (PY, [PY, "-m", "sessionphone.bridge.bot", "ada"]), "the command line is as it was"
    assert env["PYTHONSAFEPATH"] == "1"
    assert env["DC_SOMETHING_OF_THE_JOBS"] == "carried", "the job's own environment is carried"
    assert os.environ.get("PYTHONSAFEPATH") == before, "this process's own environment is not changed"


def test_the_default_exec_is_execve(monkeypatch):
    monkeypatch.setattr(service, "named_python", lambda *a, **k: LINK)
    seen = []
    monkeypatch.setattr(service.os, "execve", lambda python, argv, env: seen.append(env.get("PYTHONSAFEPATH")))
    monkeypatch.setattr(service.os, "execv", lambda *a: pytest.fail(f"execv, which takes no environment: {a}"))
    service.exec_bot("ada")
    assert seen == ["1"]


def test_the_command_line_has_no_flag_of_its_own():
    assert service.bot_command(LINK, "ada") == [LINK, "-m", "sessionphone.bridge.bot", "ada"]


def test_bot_environ_is_a_copy():
    mine = {"A": "1"}
    assert service.bot_environ(mine) == {"A": "1", "PYTHONSAFEPATH": "1"}
    assert mine == {"A": "1"}


def _start_in(root, env):
    """`python -m sessionphone.<a module that is not there>`, standing in ROOT:
    python imports the package first, from wherever its path finds it."""
    return subprocess.run([sys.executable, "-m", "sessionphone.no_such_module_here"], cwd=root, env=env,
                          capture_output=True, text=True, timeout=60, check=False)


@pytest.fixture
def root(tmp_path):
    """A bot's root that holds a `sessionphone` of its own: one line, exit 7."""
    decoy = tmp_path / "sessionphone"
    decoy.mkdir()
    (decoy / "__init__.py").write_text('print("DECOY: the root\'s own sessionphone ran", flush=True)\nraise SystemExit(7)\n')
    return tmp_path


def _clean():
    return {k: v for k, v in os.environ.items() if k not in ("PYTHONSAFEPATH", "PYTHONPATH")}


def test_known_bad_without_it_the_roots_own_sessionphone_is_the_start(root):
    r = _start_in(root, _clean())
    assert r.returncode == 7 and "DECOY" in r.stdout, (r.returncode, r.stdout, r.stderr)


def test_with_bot_environ_the_roots_own_sessionphone_is_not_looked_for(root):
    r = _start_in(root, service.bot_environ(_clean()))
    assert "DECOY" not in r.stdout + r.stderr, (r.stdout, r.stderr)
    assert r.returncode == 1 and "no_such_module_here" in r.stderr, (r.returncode, r.stderr)


class Execd(Exception):
    pass


def _relink_setup(monkeypatch, tmp_path, swap):
    from sessionphone.bridge import bot
    exe = tmp_path / "libexec" / "session-phone"
    exe.parent.mkdir()
    exe.write_bytes(b"old interpreter")
    monkeypatch.setattr(bot.sys, "executable", str(exe))
    monkeypatch.setattr(bot.sys, "argv", ["bot", "ada"])
    # bot takes --record out of sys.argv at import and keeps it here; under
    # pytest it is empty, so set it, or a re-exec that drops it would pass
    monkeypatch.setattr(bot, "RECORD_ARGV", ["--record"])
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    monkeypatch.setattr(bot, "log", [].append)

    def named(name, python):
        if swap:
            new = exe.with_name("new")
            new.write_bytes(b"new interpreter")
            os.replace(new, exe)
        return str(exe)

    monkeypatch.setattr(bot, "named_python", named)
    calls = []

    def execv(path, argv):
        calls.append((path, list(argv), os.environ.get("PYTHONSAFEPATH")))
        raise Execd

    monkeypatch.setattr(bot.os, "execv", execv)
    monkeypatch.setattr(bot.os, "execve", lambda *a: pytest.fail(
        f"execve: relink must hand on this process's environment: {a[:2]}"))
    return bot, exe, calls


def test_relink_re_execs_by_execv_so_the_safe_path_is_inherited(monkeypatch, tmp_path):
    bot, exe, calls = _relink_setup(monkeypatch, tmp_path, swap=True)
    with pytest.raises(Execd):
        bot.relink()
    assert calls == [(str(exe), [str(exe), "-m", "sessionphone.bridge.bot", "ada", "--record"], "1")]


def test_relink_re_exec_carries_only_the_last_record_switch(monkeypatch, tmp_path):
    bot, exe, calls = _relink_setup(monkeypatch, tmp_path, swap=True)
    monkeypatch.setattr(bot, "RECORD_ARGV", ["--record", "--no-record"])
    with pytest.raises(Execd):
        bot.relink()
    assert calls == [(str(exe), [str(exe), "-m", "sessionphone.bridge.bot", "ada", "--no-record"], "1")]


def test_relink_re_exec_adds_no_switch_when_none_was_given(monkeypatch, tmp_path):
    bot, exe, calls = _relink_setup(monkeypatch, tmp_path, swap=True)
    monkeypatch.setattr(bot, "RECORD_ARGV", [])
    with pytest.raises(Execd):
        bot.relink()
    assert calls == [(str(exe), [str(exe), "-m", "sessionphone.bridge.bot", "ada"], "1")]


def test_relink_leaves_a_fresh_link_alone(monkeypatch, tmp_path):
    bot, _exe, calls = _relink_setup(monkeypatch, tmp_path, swap=False)
    assert bot.relink() is None
    assert calls == []
