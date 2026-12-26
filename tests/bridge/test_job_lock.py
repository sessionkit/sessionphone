"""main()'s outbox loop holds a job's lock while it works on it (sessionphone.jobs),
so a tool that gives up can tell "at work" from "not taken". Fakes only.
"""
import contextlib
import fcntl
import json
import threading
import time
import types

import pytest

from sessionphone import jobs
from sessionphone.bridge import bot


class Done(Exception):
    """Ends main()'s loop at its first sleep: one pass of the outbox."""


class Time:
    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, s):
        raise Done


@pytest.fixture
def one_pass(monkeypatch, tmp_path):
    """One pass of the loop over one file job; `sent` holds what withdraw() said during each send."""
    out, stop, sent = tmp_path / "outbox", threading.Event(), []
    out.mkdir()
    job = out / "00.json"
    chat = types.SimpleNamespace(send_message=lambda **kw: sent.append(jobs.withdraw(job)) or types.SimpleNamespace(id=77))
    account = types.SimpleNamespace(
        is_configured=lambda: True, start_io=lambda: None, get_config=lambda k: "bot@test", get_contacts=list,
        get_contact_by_addr=lambda a: None, get_chat_by_id=lambda cid: chat)
    for name, value in {
            "check_root": lambda: None, "check_stt": lambda: None, "relink": lambda: None, "OUTBOX": out,
            "Rpc": lambda **kw: contextlib.nullcontext(), "server_choice": lambda: (None, "package", "test"),
            "DeltaChat": lambda rpc: types.SimpleNamespace(get_all_accounts=lambda: [account]),
            "sweep": lambda a: None, "handle_events": lambda a: stop.wait(), "alive_or_exit": lambda t, dog: None,
            "INVITE": None, "CALLS": False, "time": Time(), "gate": lambda account, cid, listing, what: cid,
            "resolve_chat": lambda account, ref, listing: 7}.items():
        monkeypatch.setattr(bot, name, value)
    monkeypatch.setattr(bot.dc_env, "HOST_PROBLEM", None)
    lst = tmp_path / "channels.txt"
    lst.write_text("ann  chat:7\n")
    lst.chmod(0o600)
    monkeypatch.setenv("DC_CHANNELS_FILE", str(lst))
    (tmp_path / "note.txt").write_text("hello")
    job.write_text(json.dumps({"chat_id": 7, "file": str(tmp_path / "note.txt")}))

    def run():
        try:
            with pytest.raises(Done):
                bot.main()
        finally:
            stop.set()
    return types.SimpleNamespace(run=run, job=job, sent=sent)


def test_a_job_is_locked_while_it_is_sent_and_gone_after(one_pass):
    one_pass.run()
    assert one_pass.sent == ["working"]
    assert not one_pass.job.exists()


def test_a_job_its_writer_is_withdrawing_is_not_sent(one_pass):
    with open(one_pass.job) as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        one_pass.run()
    assert one_pass.sent == []
    assert one_pass.job.exists()        # left to the writer, who unlinks it


def test_a_job_that_cannot_be_opened_is_logged_once(one_pass, monkeypatch):
    lines, passes = [], []

    def sleep(self, s):
        passes.append(s)
        if len(passes) == 3:
            raise Done
    monkeypatch.setattr(Time, "sleep", sleep)
    monkeypatch.setattr(bot, "log", lines.append)
    monkeypatch.setattr(bot, "_SAID_ONCE", set())
    one_pass.job.unlink()
    one_pass.job.symlink_to(one_pass.job.parent / "a-directory")
    one_pass.job.parent.joinpath("a-directory").mkdir()      # a directory: open() refuses it, root or not
    one_pass.run()
    assert len(passes) == 3 and one_pass.sent == []
    assert [x for x in lines if one_pass.job.name in x] == [
        "JOB LEFT in the outbox, not sent: 00.json is locked by its writer, or cannot be opened"]


def test_a_job_already_gone_is_not_logged(one_pass, monkeypatch):
    lines = []
    monkeypatch.setattr(bot, "log", lines.append)
    monkeypatch.setattr(bot, "_SAID_ONCE", set())
    monkeypatch.setattr(jobs, "take", lambda f: f.unlink())
    one_pass.run()
    assert not [x for x in lines if one_pass.job.name in x]


def test_the_bots_stamp_says_it_locks(one_pass):
    one_pass.run()
    assert jobs.read_stamp(one_pass.job.parent)[jobs.LOCKS] is True
