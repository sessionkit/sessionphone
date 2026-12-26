"""seat.has_box: `message path NAME`, False only on sessionmail's "no box" (exit 2).

seat._run and seatmail.resolve_message are fakes: no `message` is run.
"""
import subprocess

import pytest

from sessionphone import seat

EXE = "/opt/fake/bin/message"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))


def _fake(monkeypatch, answer, exe=EXE):
    ran = []
    monkeypatch.setattr(seat.seatmail, "resolve_message", lambda env: exe)

    def run(argv, env, timeout):
        ran.append((argv, env, timeout))
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, answer, stdout="", stderr="")
    monkeypatch.setattr(seat, "_run", run)
    return ran


@pytest.mark.parametrize("rc, want", [(0, True), (2, False), (1, True), (3, True), (127, True)])
def test_only_exit_2_is_no_box(monkeypatch, rc, want):
    ran = _fake(monkeypatch, rc)
    assert seat.has_box({}, {"PATH": "/usr/bin"}, "pip") is want
    [(argv, env, timeout)] = ran
    assert argv == [EXE, "path", "pip"]
    assert env["PATH"].split(":")[0] == "/opt/fake/bin"
    assert timeout == seat.PAGE_TIMEOUT_S


@pytest.mark.parametrize("err", [OSError("gone"), subprocess.TimeoutExpired(["message"], 1),
                                 subprocess.SubprocessError("odd")])
def test_a_run_that_fails_is_a_box(monkeypatch, err):
    ran = _fake(monkeypatch, err)
    assert seat.has_box({}, {}, "pip") is True
    assert ran and ran[0][0] == [EXE, "path", "pip"]


def test_no_message_is_a_box(monkeypatch):
    ran = _fake(monkeypatch, 2, exe=None)
    assert seat.has_box({}, {}, "pip") is True
    assert ran == []


def test_the_timeout_is_passed(monkeypatch):
    ran = _fake(monkeypatch, 0)
    seat.has_box({}, {}, "desk", timeout=3)
    assert ran[0][2] == 3
