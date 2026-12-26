"""The xdc payload and job reach python on stdin, never as an argument.

Fakes only: the real tools against a tmp outbox and a fake bot thread.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time

import pytest

from sessionphone import jobs
from sessionphone.bridge import calls

ROOT = pathlib.Path(__file__).resolve().parents[1]
CANARY = "CANARY-8f3a91"
PAYLOAD = json.dumps({"q": 'say "hi"', "nl": "a\nb", "u": "caf\u00e9 \u00fc", "d": "-x --y",
                      "c": CANARY}, ensure_ascii=False)


def _allow(tmp_path):
    p = tmp_path / "channels.txt"
    p.write_text("family  chat:42\n")
    p.chmod(0o600)


class Keeper:
    """A fake bot: keeps each job, acks it ok, unlinks it."""

    def __init__(self, *outboxes):
        self.outs, self.jobs, self.stop = outboxes, [], threading.Event()
        self.t = threading.Thread(target=self.loop)

    def loop(self):
        while not self.stop.is_set():
            for out in self.outs:
                for f in sorted(out.glob("*.json")) if out.exists() else []:
                    job = json.loads(f.read_text())
                    self.jobs.append(dict(job))
                    calls.ack_write(job.get("ack"), True, "kept")
                    f.unlink()
            time.sleep(0.05)

    def __enter__(self):
        self.t.start()
        return self

    def __exit__(self, *a):
        self.stop.set()
        self.t.join()


def _env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DC_")}
    env.update(DC_ROOT=str(tmp_path / "root"), DC_OUTBOX=str(tmp_path / "outbox"),
               DC_OUTBOX_PUBLIC=str(tmp_path / "public"), HOME=str(tmp_path / "home"),
               DC_TAKEN_WAIT="0")
    env.update(extra)
    return env


def _run(tmp_path, tool, *args, stdin="", bindir=None, env=None):
    """Run a tool against a Keeper; return (process, kept jobs without ack)."""
    _allow(tmp_path)
    for d in (tmp_path / "outbox", tmp_path / "public"):
        d.mkdir(parents=True, exist_ok=True)
        jobs.stamp_path(d).write_text(json.dumps(       # a bot that reads every key
            {"pid": os.getpid(), "started": "2030-12-08T23:34:56+1100",
             "keys": ["webxdc_realtime", "webxdc_update", "payload", "info", "summary",
                      "ack"]}))
    with Keeper(tmp_path / "outbox", tmp_path / "public") as k:
        r = subprocess.run([str(bindir or ROOT / "bin") + "/" + tool, *args],
                           input=stdin, env=env or _env(tmp_path), capture_output=True,
                           text=True, timeout=60, check=False)
    kept = []
    for j in k.jobs:
        j.pop("ack", None)
        kept.append(j)
    return r, kept


@pytest.mark.parametrize("tool", ["dc-xdc-update", "dc-xdc-realtime"])
def test_dash_queues_the_same_job_as_the_argument(tmp_path, tool):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r1, by_arg = _run(tmp_path / "a", tool, "7", PAYLOAD)
    r2, by_stdin = _run(tmp_path / "b", tool, "7", "-", stdin=PAYLOAD)
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    assert len(by_arg) == 1 and by_arg == by_stdin
    assert by_stdin[0]["payload"] == json.loads(PAYLOAD)


def _recording_bin(tmp_path):
    """bin/ copied (symlinks kept) beside a src symlink; DC_PYTHON and PATH python3
    are a script that logs its arguments, then execs the real interpreter."""
    home = tmp_path / "home_repo"
    home.mkdir()
    shutil.copytree(ROOT / "bin", home / "bin", symlinks=True)
    (home / "src").symlink_to(ROOT / "src")
    log = tmp_path / "py.log"
    shim = tmp_path / "shim"
    shim.mkdir()
    rec = shim / "python3"
    rec.write_text(f'#!/bin/sh\nprintf \'START\\n\' >> "{log}"\n'
                   f'for a in "$@"; do printf \'%s\\n\' "$a" >> "{log}"; done\n'
                   f'exec "{sys.executable}" "$@"\n')
    rec.chmod(0o755)
    return home / "bin", rec, log


@pytest.mark.parametrize("tool", ["dc-xdc-update", "dc-xdc-realtime"])
@pytest.mark.parametrize("form", ["dash", "arg"])
def test_no_python_carries_the_payload(tmp_path, tool, form):
    bindir, rec, log = _recording_bin(tmp_path)
    secret = json.dumps({"c": CANARY})
    env = _env(tmp_path, DC_PYTHON=str(rec),
               PATH=f"{rec.parent}{os.pathsep}{os.environ['PATH']}")
    args = ("7", "-") if form == "dash" else ("7", secret)
    r, kept = _run(tmp_path, tool, *args, stdin=secret if form == "dash" else "",
                   bindir=bindir, env=env)
    assert r.returncode == 0, r.stderr
    assert kept and kept[0]["payload"] == {"c": CANARY}
    text = log.read_text()
    assert text.count("START") >= 3, text          # the recorder worked
    assert CANARY not in text


@pytest.mark.parametrize("accepts", [True, False])
def test_jobs_check_dash_reads_stdin_like_the_argument(tmp_path, accepts):
    out = tmp_path / "outbox"
    out.mkdir()
    jobs.stamp_path(out).write_text(json.dumps(
        {"pid": os.getpid(), "started": "2030-12-08T23:34:56+1100",
         "keys": ["text", "chat_id", "ack"] if accepts else ["text"]}))
    job = json.dumps({"chat_id": 1, "text": "hi"})
    base = [sys.executable, "-m", "sessionphone.jobs", "check", "--outbox", str(out),
            "--tool", "t"]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    a = subprocess.run([*base, job], env=env, capture_output=True, text=True, cwd=tmp_path,
                       check=False)
    s = subprocess.run([*base, "-"], input=job, env=env, capture_output=True, text=True,
                       cwd=tmp_path, check=False)
    assert a.returncode == s.returncode == (0 if accepts else 3), (a.stderr, s.stderr)


def test_realtime_dash_not_json_exits_1_and_queues_nothing(tmp_path):
    r, kept = _run(tmp_path, "dc-xdc-realtime", "7", "-", stdin="{not json")
    assert r.returncode == 1
    assert "PAYLOAD_JSON is not JSON" in r.stderr
    assert kept == [] and not list((tmp_path / "outbox").glob("*.json*"))


def test_update_dash_empty_stdin_exits_as_empty_argument_does(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    r0, k0 = _run(tmp_path / "a", "dc-xdc-update", "7", "")
    r1, k1 = _run(tmp_path / "b", "dc-xdc-update", "7", "-", stdin="")
    assert r1.returncode == r0.returncode != 0
    assert k0 == k1 == []
