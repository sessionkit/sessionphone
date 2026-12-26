"""A Session View's live feed ends with the view, however the view ends.

The view's follower holds a lock on a file while it runs (viewlock.py) and
names it when it binds; the bot drops the feed once the lock has been free for
DC_XDC_FEED_VIEW_GONE_S. The locks and the killed processes here are real; the
feed's clock is a fake one that the tests move, and there is no bot, account or
heard log but those under tmp_path.
"""
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

import pytest
import test_xdc_feed as feed_tests  # its fakes: Msg, Clock, make(), the fake bot
import test_xdc_realtime as rt_tests

from sessionphone import channels, viewlock
from sessionphone.bridge import bot, dc_env, xdc_feed
from sessionphone.view import follower

ROOT = pathlib.Path(__file__).resolve().parents[2]
GONE = xdc_feed.VIEW_GONE_S
HOUR = 3600.0
bot_feed = feed_tests.bot_feed      # the fixture: bot.XDC_FEED over tmp


@pytest.fixture(autouse=True)
def _own_home(tmp_path, monkeypatch):
    for name, key in (("home", "HOME"), ("tmp", "TMPDIR")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(key, str(tmp_path / name))


@pytest.fixture
def procs():
    """Processes a test starts; none outlives it."""
    out = []
    yield out
    for p in out:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=30)
        if p.stdout:
            p.stdout.close()


def until(what, why):
    """Wait for a real process, never for the feed's clock."""
    end = time.monotonic() + 30
    while not what():
        assert time.monotonic() < end, why
        time.sleep(0.02)


def view(procs, lock):
    """A live process that holds LOCK as a view's follower does."""
    p = subprocess.Popen([sys.executable, "-c", "import sys, time\nfrom sessionphone import viewlock\n"
                          "f = viewlock.take(sys.argv[1])\nprint('held', flush=True)\ntime.sleep(600)", str(lock)],
                         stdout=subprocess.PIPE, text=True)
    procs.append(p)
    assert p.stdout.readline() == "held\n"
    return p


def kill(p):
    p.send_signal(signal.SIGKILL)       # no goodbye: no handler, no finally
    assert p.wait(timeout=30) == -signal.SIGKILL


def saved(feed):
    return json.loads(feed.path.read_text())["feeds"]


def spend(feed, seconds, step=1.0):
    feed_tests.pump(feed, round(seconds / step), step)


def vet(mid):
    return feed_tests.Msg(mid), 42


# --- the view is gone ---------------------------------------------------------

def test_a_killed_views_feed_ends_within_the_time(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    spend(feed, 10)
    kill(p)
    spend(feed, GONE - 10)
    assert feed.bound() == [844]        # not at the first look: a view may be starting again
    spend(feed, 10 + 2 * xdc_feed.VIEW_CHECK_S)
    assert feed.bound() == [] and saved(feed) == []
    assert any("msg 844: its view has been gone for" in x for x in feed.logged)


def test_a_killed_views_feed_is_not_taken_up_at_a_start(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    kill(p)
    again = feed_tests.make(tmp_path)
    assert again.resume(vet) == [] and saved(again) == []
    assert any("msg 844: not resumed, feed stopped (its view is gone)" in x for x in again.logged)


def test_a_lock_file_that_is_gone_is_a_view_that_is_gone(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), tmp_path / "view.lock"
    view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=str(lock))
    lock.unlink()
    assert feed_tests.make(tmp_path).resume(vet) == []


# --- bound by hand --------------------------------------------------------------

def test_a_feed_bound_by_hand_stays_through_the_time_and_a_start(tmp_path):
    feed = feed_tests.make(tmp_path)
    feed.bind(844, 42, feed_tests.Msg())
    spend(feed, 20 * GONE, 5)
    assert feed.bound() == [844] and "view" not in saved(feed)[0]
    again = feed_tests.make(tmp_path)
    assert again.resume(vet) == [844]
    spend(again, 20 * GONE, 5)
    assert again.bound() == [844]
    assert again.stop_job(844) == "stopped feeding msg 844" and saved(again) == []


def test_a_bind_by_hand_of_a_views_feed_makes_it_one_by_hand(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    assert feed.bind(844, 42, feed_tests.Msg()) == "already feeding msg 844"
    kill(p)
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]
    assert feed_tests.make(tmp_path).resume(vet) == [844]


def test_a_view_does_not_take_over_a_feed_bound_by_hand(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg())
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    kill(p)
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]


def test_an_old_bindings_file_loads_as_bound_by_hand(tmp_path):
    p = tmp_path / "root" / xdc_feed.FILE
    p.parent.mkdir()
    p.write_text(json.dumps({"v": 1, "feeds": [
        {"msg_id": 844, "chat_id": 42, "feed": "heard", "since": "2030-12-08T09:00:00+0000"}]}))
    feed = feed_tests.make(tmp_path)
    assert feed.resume(vet) == [844]
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]
    assert saved(feed) == [{"msg_id": 844, "chat_id": 42, "feed": "heard", "since": "2030-12-08T09:00:00+0000"}]


# --- the view lives ---------------------------------------------------------------

def test_a_live_views_feed_stays_over_many_periods_a_sleep_and_a_start(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    spend(feed, 20 * GONE, 5)
    p.send_signal(signal.SIGSTOP)       # it runs no code at all, as on a machine asleep
    feed.clock.tick(9 * HOUR)
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]
    again = feed_tests.make(tmp_path)
    assert again.resume(vet) == [844]
    spend(again, 3 * GONE)
    assert again.bound() == [844]
    kill(p)
    spend(again, GONE + 2 * xdc_feed.VIEW_CHECK_S)
    assert again.bound() == []          # a resumed feed still ends with its view


def test_a_view_started_again_in_time_keeps_its_feed(tmp_path, procs):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    p = view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    for _ in range(3):                  # the free times never add up
        kill(p)
        spend(feed, GONE - 10)
        p = view(procs, lock)
        spend(feed, 10)
    assert feed.bound() == [844]


def test_a_lock_that_cannot_be_read_never_drops_a_feed(tmp_path, procs, monkeypatch):
    feed, lock = feed_tests.make(tmp_path), str(tmp_path / "view.lock")
    view(procs, lock)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)

    def broken(path):
        raise PermissionError(13, "no", path)
    monkeypatch.setattr(viewlock, "held", broken)
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]
    assert any("cannot be read (PermissionError" in x for x in feed.logged)
    with pytest.raises(xdc_feed.Refused, match="cannot be read"):       # and none is bound on one
        feed.bind(845, 42, feed_tests.Msg(845), view=lock)


def test_a_view_that_holds_no_lock_binds_nothing(tmp_path):
    feed = feed_tests.make(tmp_path)
    with pytest.raises(xdc_feed.Refused, match="no running view holds"):
        feed.bind(844, 42, feed_tests.Msg(), view=str(tmp_path / "view.lock"))
    assert feed.bound() == []


# --- the whole road: the real follower, the real tool, the bot's job --------------

def test_the_real_follower_holds_its_lock_until_it_is_killed(tmp_path, procs, monkeypatch):
    """The follower as a process of its own, with the dc-* tools stood in."""
    tools, state = tmp_path / "tools", tmp_path / "state"
    tools.mkdir()
    for name, body in (("dc-send-file", "echo 'dc-send-file: sent a.xdc to chat 42, msg 844'"),
                       ("dc-xdc-update", ":"),
                       ("dc-xdc-realtime", f'[ "$1" = --feed ] && echo "$* $DC_XDC_FEED_VIEW" >> "{tmp_path}/asked"')):
        (tools / name).write_text(f"#!/bin/sh\n{body}\nexit 0\n")
        (tools / name).chmod(0o755)
    listing = tmp_path / "channels.txt"
    listing.write_text(f"owner  me@example.org  key:{'A' * 40}\n")
    listing.chmod(0o600)
    (tmp_path / "log.jsonl").write_text("")
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    p = subprocess.Popen([sys.executable, "-m", "sessionphone.view.follower", str(tmp_path / "log.jsonl"), "--follow",
                          "--state", str(state), "--channel", "owner", "--channels-file", str(listing),
                          "--title", "Probe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(p)
    log = state / "follower.log"
    until(lambda: log.exists() and "following from" in log.read_text(), "the follower never began")
    lock = str(state / viewlock.FILE)
    assert (tmp_path / "asked").read_text() == f"--feed 844 {lock}\n"
    feed = feed_tests.make(tmp_path)
    feed.bind(844, 42, feed_tests.Msg(), view=lock)
    spend(feed, 3 * GONE)
    assert feed.bound() == [844]
    kill(p)
    until(lambda: not viewlock.held(lock), "the lock outlived the follower")
    assert "--stop" not in (tmp_path / "asked").read_text()
    spend(feed, GONE + 2 * xdc_feed.VIEW_CHECK_S)
    assert feed.bound() == []


def test_a_follower_that_cannot_lock_asks_for_no_feed(tmp_path):
    """Bound with no lock, the feed would be one by hand, and outlive a killed view."""
    listing = tmp_path / "channels.txt"
    listing.write_text(f"owner  me@example.org  key:{'A' * 40}\n")
    listing.chmod(0o600)
    asked, notes = [], []
    fol = follower.Follower(str(tmp_path / "log.jsonl"), str(tmp_path / "state"),
                            follower.DcSender(run=lambda argv, **kw: asked.append(argv)), str(listing), "owner",
                            "Probe", note=notes.append)
    fol.state.update(msg_id=844, chat_id=42, key="A" * 40)
    (tmp_path / "state" / viewlock.FILE).mkdir()
    assert fol.words(True) is False and asked == []
    assert "live words not confirmed" in notes[-1] and "cannot be locked" in notes[-1]


def test_the_tool_carries_the_views_lock_into_the_bots_binding(bot_feed, tmp_path, procs, monkeypatch):
    rt_tests._allow(tmp_path)
    lock = str(tmp_path / "a view's.lock")
    view(procs, lock)
    env = {k: v for k, v in os.environ.items() if not k.startswith("DC_")}
    env.update(DC_ROOT=str(tmp_path / "root"), DC_OUTBOX=str(tmp_path / "outbox"),
               DC_OUTBOX_PUBLIC=str(tmp_path / "public"), DC_TAKEN_WAIT="5", DC_XDC_FEED_VIEW=lock)
    with feed_tests.FeedBot(tmp_path, rt_tests.FakeAccount(feed_tests.Msg(844))):
        r = subprocess.run([str(ROOT / "bin" / "dc-xdc-realtime"), "--feed", "844"], env=env, capture_output=True,
                           text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    assert [(f["msg_id"], f["view"]) for f in saved(bot_feed)] == [(844, lock)]


@pytest.mark.parametrize("view", ["", "view.lock", 7, True, ["/x"], "/x\0y"])
def test_a_job_with_a_bad_lock_path_is_refused(bot_feed, tmp_path, view):
    with pytest.raises(channels.Refused, match="full path of a lock file"):
        bot.xdc_feed_job(rt_tests.FakeAccount(feed_tests.Msg(844)), {"webxdc_realtime_feed": 844, "view": view},
                         rt_tests.listing(tmp_path, 42))
    assert bot_feed.bound() == []


def test_the_time_is_a_setting(tmp_path, monkeypatch):
    assert dc_env.XDC_FEED_VIEW_GONE_S == GONE == 120.0
    assert re.search(r'^DC_XDC_FEED_VIEW_GONE_S="\$\{DC_XDC_FEED_VIEW_GONE_S:-120\}"$',
                     (ROOT / "bin" / "dc-env").read_text(), re.MULTILINE)
    r = subprocess.run([sys.executable, "-c", "from sessionphone.bridge import dc_env\n"
                        "print(dc_env.XDC_FEED_VIEW_GONE_S)"],
                       env={**os.environ, "DC_XDC_FEED_VIEW_GONE_S": "45"}, capture_output=True, text=True,
                       timeout=60, check=False)
    assert r.stdout == "45.0\n", r.stderr
    monkeypatch.setattr(dc_env, "XDC_FEED_VIEW_GONE_S", 45.0)
    assert bot.xdc_feed_make(tmp_path / "f.json", tmp_path / "heard").view_gone == 45.0
