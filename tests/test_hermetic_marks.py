"""The worker fence's marks (hermetic suites design v2, Lever B2): a test that serves on 127.0.0.1
carries needs_localhost, one that reads the process table carries needs_host, each by hand, and
HERMETIC=1 skips a marked test by that name. Each case runs pytest on one test in a child, so the
conftest's hooks are what is measured."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SERVES = "tests/web/test_server.py::test_a_challenge_is_used_once"                                # needs_localhost
PS = "tests/test_dc_live_pidfile.py::test_a_bot_pid_copied_from_another_root_is_not_this_roots_bot"  # needs_host
PLAIN = "tests/web/test_enrol_qr.py::test_the_url_carries_the_code_in_the_fragment_only"          # no mark


def pytest_child(*args, hermetic):
    env = {k: v for k, v in os.environ.items() if k not in ("HERMETIC", "PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER")}
    if hermetic:
        env["HERMETIC"] = "1"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=300, check=False)


def test_a_marked_test_carries_its_mark_and_a_plain_one_none():
    r = pytest_child("--collect-only", "-m", "needs_localhost or needs_host", SERVES, PS, PLAIN, hermetic=False)
    assert "test_a_challenge_is_used_once" in r.stdout, r.stdout + r.stderr
    assert "test_a_bot_pid_copied_from_another_root" in r.stdout, r.stdout
    assert "test_the_url_carries_the_code" not in r.stdout, r.stdout


def test_hermetic_skips_a_marked_test_by_its_name():
    r = pytest_child(SERVES, PS, hermetic=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "2 skipped" in r.stdout, r.stdout
    assert "needs_localhost: HERMETIC=1" in r.stdout and "needs_host: HERMETIC=1" in r.stdout, r.stdout


def test_hermetic_still_runs_a_test_with_no_mark():
    r = pytest_child(PLAIN, hermetic=True)
    assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout + r.stderr


@pytest.mark.needs_localhost
def test_without_hermetic_a_marked_test_runs():
    r = pytest_child(SERVES, hermetic=False)
    assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout + r.stderr


def test_the_marks_are_registered():
    r = pytest_child("--markers", hermetic=False)
    assert "@pytest.mark.needs_localhost:" in r.stdout and "@pytest.mark.needs_host:" in r.stdout, r.stdout
