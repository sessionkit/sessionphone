"""The bot's webxdc app registry (DC_XDC_APPS) and a registered app's mail.

xdc_apps.py reads the [app.NAME] file; bot.xdc_update asks core which app an
instance is (only when there is a registry with a row) and mails a
registered app this account shared to its row's box.

Fakes only, copied from tests/bridge/test_xdc_in.py: no account, no
rpc-server, no mail. Every file is under tmp_path.
"""
import json
import os
import subprocess
import sys
import threading

import pytest

from sessionphone.bridge import bot, xdc_apps

# --- fakes (as tests/bridge/test_xdc_in.py's) -------------------------------------------


class FakeMessage:
    """get_webxdc_status_updates(n) returns the updates with serial > n.
    get_webxdc_info answers INFO (or raises it) and counts its calls."""

    def __init__(self, updates, chat_id=7, info=None):
        self.updates = updates
        self.chat_id = chat_id
        self.info = {"name": "Annotate", "isAppSender": True} if info is None else info
        self.info_calls = 0

    def get_webxdc_status_updates(self, last_known_serial=0):
        return [u for u in self.updates if u["serial"] > last_known_serial]

    def get_snapshot(self):
        return type("Snap", (), {"chat_id": self.chat_id})()

    def get_webxdc_info(self):
        self.info_calls += 1
        if isinstance(self.info, BaseException):
            raise self.info
        return self.info


class FakeAccount:
    def __init__(self, msg):
        self.msg = msg

    def get_message_by_id(self, mid):
        return self.msg


class Event:
    def __init__(self, msg_id, serial):
        self.kind = "WebxdcStatusUpdate"
        self.msg_id = msg_id
        self.status_update_serial = serial


NOTES = {"type": "notes", "text": "a note"}
DOC = {"type": "doc", "text": "a doc"}
ACK = {"type": "ack"}
SET_TAP = {"from": "xdc", "kind": "set", "path": ["ears"], "value": True}
NO_FROM = {"app": "tm", "kind": "beat"}


REAL_MAIL_IN = bot.mail_in
LISTED = bot.Channel("CH", "", None)


def _write(path, text, mode=0o600):
    path.write_text(text)
    os.chmod(path, mode)
    return path


def _load(path):
    return xdc_apps.load(path, bot.xdc_parse_match)


GOOD = '''
[app.Annotate]
mail = "pat"
match = "type=notes"

[app."h5 settings"]
mail = "settings-desk"
'''


# --- the file ---------------------------------------------------------------------------


def test_a_good_file_gives_its_rows(tmp_path):
    rows, refused = _load(_write(tmp_path / "apps.toml", GOOD))
    assert refused == []
    assert rows == {
        "Annotate": xdc_apps.Row("Annotate", "pat", (("type", "notes"),)),
        "h5 settings": xdc_apps.Row("h5 settings", "settings-desk", ()),
    }


@pytest.mark.parametrize("row", [
    'nope = 1\nmail = "x"',
    'file = "a.jsonl"\nmail = "x"',
    'from = "me"\nmail = "x"',
    'match = "a=b"',
    'mail = "pat+memory"',
    'mail = "pat@hub"',
    'mail = "a b"',
    'mail = ""',
    'mail = 7',
    'mail = "x"\nmatch = 3',
    'mail = "x"\nmatch = "a=b,nokey"',
    'mail = "-s"',
    'mail = ".x"',
    'mail = "pat\\n"',
])
def test_each_row_refusal_leaves_the_other_row(tmp_path, row):
    text = f'[app.Bad]\n{row}\n\n[app.Good]\nmail = "pat"\n'
    rows, refused = _load(_write(tmp_path / "apps.toml", text))
    assert list(rows) == ["Good"]
    assert len(refused) == 1 and "Bad" in refused[0]


def test_a_row_that_is_not_a_table_is_refused(tmp_path):
    rows, refused = _load(_write(tmp_path / "apps.toml", 'app.Bad = 3\n[app.Good]\nmail = "pat"\n'))
    assert list(rows) == ["Good"] and len(refused) == 1 and "Bad" in refused[0]


def test_a_missing_file_is_refused(tmp_path):
    with pytest.raises(xdc_apps.Refused):
        _load(tmp_path / "none.toml")


def test_not_toml_is_refused(tmp_path):
    with pytest.raises(xdc_apps.Refused, match="TOML"):
        _load(_write(tmp_path / "apps.toml", "[app.Annotate\nmail="))


def test_a_top_level_key_beside_app_is_refused(tmp_path):
    with pytest.raises(xdc_apps.Refused, match="other"):
        _load(_write(tmp_path / "apps.toml", 'other = 1\n' + GOOD))


def test_app_not_a_table_is_refused(tmp_path):
    with pytest.raises(xdc_apps.Refused):
        _load(_write(tmp_path / "apps.toml", 'app = 1\n'))


def test_another_uids_file_is_refused(tmp_path, monkeypatch):
    path = _write(tmp_path / "apps.toml", GOOD)
    other = os.stat(path).st_uid + 1
    assert "uid" in xdc_apps.private_problem(os.stat(path), getuid=lambda: other)
    # load() takes no getuid: the default, bound at def time, is swapped for this test
    monkeypatch.setattr(xdc_apps.private_problem, "__defaults__", (lambda: other,))
    with pytest.raises(xdc_apps.Refused, match="uid"):
        _load(path)


@pytest.mark.parametrize("mode", [0o620, 0o602])
def test_a_group_or_other_writable_file_is_refused(tmp_path, mode):
    path = _write(tmp_path / "apps.toml", GOOD, mode)
    assert oct(mode)[2:] in xdc_apps.private_problem(os.stat(path))
    with pytest.raises(xdc_apps.Refused, match=oct(mode)[2:]):
        _load(path)


def test_a_private_file_has_no_problem(tmp_path):
    assert xdc_apps.private_problem(os.stat(_write(tmp_path / "apps.toml", GOOD))) is None


# --- Registry ---------------------------------------------------------------------------


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _registry(path, clock=None):
    logged = []
    return xdc_apps.Registry(path, logged.append, bot.xdc_parse_match, clock or Clock()), logged


def test_no_path_is_no_registry():
    reg, logged = _registry(None)
    assert reg.rows() == {} and reg.row("Annotate") is None and logged == []


def test_a_good_load_is_logged(tmp_path):
    path = _write(tmp_path / "apps.toml", GOOD + '[app.Bad]\nmail = "a@b"\n')
    reg, logged = _registry(path)
    assert set(reg.rows()) == {"Annotate", "h5 settings"}
    assert logged[0] == f"webxdc apps: 2 registered from {path}: Annotate, h5 settings"
    assert len(logged) == 2 and "Bad" in logged[1]


def test_the_last_good_rows_stay_through_a_refusal_said_once(tmp_path):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, logged = _registry(path, clock)
    good = reg.rows()
    assert "Annotate" in good
    _write(path, "not toml [[[")
    for _ in range(3):
        clock.t += xdc_apps.STAT_EVERY_S + 0.1
        assert reg.rows() == good
    refusals = [ln for ln in logged if "REFUSED" in ln]
    assert len(refusals) == 1
    assert refusals[0].endswith("; the last good registry stays")


def test_a_file_mended_by_chmod_alone_is_read_again(tmp_path):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD, 0o620)
    st = os.stat(path)
    reg, logged = _registry(path, clock)
    assert reg.rows() == {}
    assert len([ln for ln in logged if "REFUSED" in ln]) == 1
    os.chmod(path, 0o600)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert os.stat(path).st_mtime_ns == st.st_mtime_ns
    clock.t += xdc_apps.STAT_EVERY_S + 0.1
    assert "Annotate" in reg.rows()


def test_a_deleted_registry_keeps_the_last_good_rows(tmp_path):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, logged = _registry(path, clock)
    good = reg.rows()
    assert "Annotate" in good
    path.unlink()
    for _ in range(3):
        clock.t += xdc_apps.STAT_EVERY_S + 0.1
        assert reg.rows() == good
    refusals = [ln for ln in logged if "REFUSED" in ln]
    assert len(refusals) == 1
    assert refusals[0].endswith("; the last good registry stays")
    _write(path, GOOD + '[app.More]\nmail = "x"\n')
    clock.t += xdc_apps.STAT_EVERY_S + 0.1
    assert set(reg.rows()) == {"Annotate", "h5 settings", "More"}


def test_the_same_refusal_is_said_again_after_a_good_load(tmp_path):
    clock = Clock()
    path = tmp_path / "apps.toml"
    reg, logged = _registry(path, clock)
    for n, text in enumerate(["not toml [[[", GOOD, "not toml [[["], 1):
        _write(path, text)
        os.utime(path, ns=(n * 10**9, n * 10**9))
        clock.t += xdc_apps.STAT_EVERY_S + 0.1
        reg.rows()
    refusals = [ln for ln in logged if "REFUSED" in ln]
    assert len(refusals) == 2
    assert refusals[0].endswith("; no app is registered")
    assert refusals[1].endswith("; the last good registry stays")


def test_a_refusal_with_none_before_is_empty(tmp_path):
    clock = Clock()
    reg, logged = _registry(tmp_path / "none.toml", clock)
    assert reg.rows() == {}
    clock.t += 5
    assert reg.rows() == {}
    assert len(logged) == 1 and logged[0].endswith("; no app is registered")


def test_a_changed_file_is_read_after_stat_every_s_and_not_before(tmp_path, monkeypatch):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, _ = _registry(path, clock)
    assert "h5 settings" in reg.rows()
    _write(path, '[app.Other]\nmail = "pat"\n')
    os.utime(path, ns=(1, 1))      # the size differs too; the mtime surely does now
    clock.t += xdc_apps.STAT_EVERY_S / 2
    assert "h5 settings" in reg.rows()
    clock.t += xdc_apps.STAT_EVERY_S
    assert list(reg.rows()) == ["Other"]


def test_an_unchanged_file_is_not_read_again(tmp_path, monkeypatch):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, _ = _registry(path, clock)
    reg.rows()
    loads = []
    real = xdc_apps.load
    monkeypatch.setattr(xdc_apps, "load", lambda *a: (loads.append(1), real(*a))[1])
    for _ in range(3):
        clock.t += xdc_apps.STAT_EVERY_S + 1
        assert "Annotate" in reg.rows()
    assert loads == []


# --- Instances ----------------------------------------------------------------------------


def test_instances_cap_drops_the_oldest_and_forget():
    inst = xdc_apps.Instances(cap=2)
    inst.put(1, "a", True)
    inst.put(2, "b", False)
    inst.put(3, "c", True)
    assert len(inst) == 2 and inst.get(1) is None
    assert inst.get(2) == ("b", False) and inst.get(3) == ("c", True)
    inst.forget(2)
    assert inst.get(2) is None and len(inst) == 1
    inst.forget(99)     # not there: no error


# --- routing, through bot.xdc_update -------------------------------------------------------


@pytest.fixture
def route(monkeypatch, tmp_path):
    """Fresh module state; a registry with Annotate (match type=notes) and
    Plain (every update); mail_in captured with its keywords."""
    path = _write(tmp_path / "apps.toml",
                  '[app.Annotate]\nmail = "pat"\nmatch = "type=notes"\n\n[app.Plain]\nmail = "desk"\n')
    logged, mailed = [], []
    monkeypatch.setattr(bot, "XDC_SEEN", {})
    monkeypatch.setattr(bot, "XDC_SENT", {})
    monkeypatch.setattr(bot, "XDC_IN", None)
    monkeypatch.setattr(bot, "XDC_MATCH", [])
    monkeypatch.setattr(bot, "PROFILE", None)
    monkeypatch.setattr(bot, "XDC_APPS", xdc_apps.Registry(path, logged.append, bot.xdc_parse_match))
    monkeypatch.setattr(bot, "XDC_INSTANCES", xdc_apps.Instances())
    monkeypatch.setattr(bot, "XDC_LOOKUP", {"failed": 0})
    monkeypatch.setattr(bot, "_SAID_ONCE", set())
    monkeypatch.setattr(bot, "mail_in", lambda *a, **k: mailed.append((a, k)))
    monkeypatch.setattr(bot, "chat_channel", lambda *a: LISTED)
    monkeypatch.setattr(bot, "log", logged.append)
    return mailed, logged


def _send(payloads, info=None, mid=1001, first=100, msg=None):
    msg = msg or FakeMessage([{"serial": first + i, "payload": p, "info": ""}
                              for i, p in enumerate(payloads)], info=info)
    for i in range(len(payloads)):
        bot.xdc_update(FakeAccount(msg), Event(mid, first + i))
    return msg


def _lines(path):
    return [json.loads(ln) for ln in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize("xdc_in", [True, False])
def test_a_registered_app_we_shared_is_mailed_to_its_box(route, monkeypatch, tmp_path, xdc_in):
    mailed, _ = route
    path = tmp_path / "xdc-in.jsonl"
    if xdc_in:
        monkeypatch.setattr(bot, "XDC_IN", path)
    _send([NOTES])
    [(args, kw)] = mailed
    assert args[1] == 7 and args[2] == "Annotate"
    assert f"(tapped in the app)  {json.dumps(NOTES)}\n" in args[3]
    assert kw["to"] == "pat" and kw["kind"] == "webxdc" and kw["channel"] == LISTED
    assert kw["headers"] == {"X-Delta-Chat-App": "Annotate", "X-Delta-Chat-App-Msg-Id": "1001"}
    assert not path.exists()


def test_an_unregistered_name_with_xdc_in_is_written(route, monkeypatch, tmp_path):
    mailed, _ = route
    path = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", path)
    _send([NOTES], info={"name": "Other", "isAppSender": True})
    assert mailed == [] and [r["payload"] for r in _lines(path)] == [NOTES]


def test_an_unregistered_name_without_xdc_in_is_the_default_mail(route):
    mailed, _ = route
    _send([NOTES], info={"name": "Other", "isAppSender": True})
    [(args, kw)] = mailed
    assert args[2] == "webxdc" and "to" not in kw and "headers" not in kw


def test_a_registered_name_someone_else_shared_is_the_default_path(route):
    mailed, _ = route
    _send([NOTES], info={"name": "Annotate", "isAppSender": False})
    [(args, kw)] = mailed
    assert args[2] == "webxdc" and "to" not in kw and "headers" not in kw


def test_a_rows_match_picks_what_is_mailed(route):
    mailed, logged = route
    _send([NOTES, DOC, ACK])
    assert [f"(tapped in the app)  {json.dumps(NOTES)}\n" in a[3] for a, _ in mailed] == [True]
    assert sum("not a tap by Annotate's match" in ln for ln in logged) == 2


def test_a_global_match_does_not_drop_a_registered_app(route, monkeypatch):
    mailed, _ = route
    monkeypatch.setattr(bot, "XDC_MATCH", [("from", "xdc")])
    _send([NOTES])
    assert len(mailed) == 1 and mailed[0][1]["to"] == "pat"
    _send([NO_FROM], info={"name": "Other", "isAppSender": True}, mid=2002)
    assert len(mailed) == 1


def test_our_echo_and_a_state_update_are_not_mailed_and_core_not_asked(route):
    mailed, _ = route
    bot.xdc_remember(1001, NOTES)
    msg = _send([NOTES, {"kind": "x-state", "type": "notes"}])
    assert mailed == [] and msg.info_calls == 0


@pytest.mark.parametrize("info", [
    RuntimeError("core said a secret thing"),
    {"name": "Annotate"},
    {"name": 7, "isAppSender": True},
    {"name": "Annotate", "isAppSender": "no"},
])
def test_a_failed_lookup_drops_the_update(route, monkeypatch, tmp_path, info):
    mailed, logged = route
    path = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", path)
    msg = _send([NOTES, NOTES], info=info)
    assert mailed == [] and not path.exists()
    assert bot.XDC_LOOKUP["failed"] == 2 and msg.info_calls == 2
    said = [ln for ln in logged if "could not say which app" in ln]
    assert len(said) == 1 and "dropped" in said[0] and "secret" not in said[0]
    assert len(bot.XDC_INSTANCES) == 0


def test_one_instance_is_asked_once_until_forgotten(route):
    mailed, _ = route
    msg = FakeMessage([])
    for s in (100, 101, 102):       # each update lands, then its event comes
        msg.updates.append({"serial": s, "payload": NOTES, "info": ""})
        bot.xdc_update(FakeAccount(msg), Event(1001, s))
    assert msg.info_calls == 1 and len(mailed) == 3
    bot.XDC_INSTANCES.forget(1001)
    msg.updates.append({"serial": 103, "payload": NOTES, "info": ""})
    bot.xdc_update(FakeAccount(msg), Event(1001, 103))
    assert msg.info_calls == 2 and len(mailed) == 4


class Done(Exception):
    """The fake account's events ran out; handle_events() loops forever."""


class Deleting:
    """An account whose one event is core's: webxdc instance MID was deleted."""

    def __init__(self, mid):
        self.events = [type("Deleted", (), {"kind": bot.EventType.WEBXDC_INSTANCE_DELETED, "msg_id": mid})()]

    def wait_for_event(self):
        if not self.events:
            raise Done
        return self.events.pop(0)


def test_handle_events_forgets_a_deleted_instance(route, monkeypatch):
    """Through handle_events(), as core says it: the instance leaves the cache,
    another stays, the feed is still told, and core is asked again after."""
    mailed, _ = route
    told = []
    monkeypatch.setattr(bot, "XDC_FEED", type("Feed", (), {"instance_deleted": lambda self, mid: told.append(mid)})())
    msg = _send([NOTES])
    _send([NOTES], mid=1002)
    assert msg.info_calls == 1 and len(bot.XDC_INSTANCES) == 2
    with pytest.raises(Done):
        bot.handle_events(Deleting(1001))
    assert bot.XDC_INSTANCES.get(1001) is None and bot.XDC_INSTANCES.get(1002) is not None
    assert told == [1001]
    msg.updates.append({"serial": 101, "payload": NOTES, "info": ""})
    bot.xdc_update(FakeAccount(msg), Event(1001, 101))
    assert msg.info_calls == 2 and len(mailed) == 3


def test_no_registry_never_asks_core(route, monkeypatch):
    mailed, _ = route
    monkeypatch.setattr(bot, "XDC_APPS", xdc_apps.Registry(None, lambda m: None, bot.xdc_parse_match))
    msg = _send([NOTES, DOC])
    assert msg.info_calls == 0 and len(mailed) == 2 and all("to" not in k for _, k in mailed)


def test_a_registry_with_no_rows_never_asks_core(route, monkeypatch, tmp_path):
    mailed, _ = route
    empty = _write(tmp_path / "empty.toml", '[app.Bad]\nmail = "a@b"\n')
    monkeypatch.setattr(bot, "XDC_APPS", xdc_apps.Registry(empty, lambda m: None, bot.xdc_parse_match))
    msg = _send([NOTES])
    assert msg.info_calls == 0 and len(mailed) == 1 and "to" not in mailed[0][1]


@pytest.mark.parametrize("ok", [False, True])
def test_the_public_profile_gates_a_registered_app(route, monkeypatch, ok):
    mailed, _ = route
    monkeypatch.setattr(bot, "PROFILE", "public")
    asked = []
    monkeypatch.setattr(bot, "inbound_ok", lambda acc, chat_id, kind: (asked.append(kind), ok)[1])
    _send([NOTES])
    assert asked == ["webxdc"]
    assert len(mailed) == (1 if ok else 0)
    if ok:
        assert mailed[0][1]["to"] == "pat"


@pytest.mark.parametrize("profile", [None, "public"])
def test_a_registered_skip_logs_the_payload_only_off_the_public_profile(route, monkeypatch, profile):
    mailed, logged = route
    monkeypatch.setattr(bot, "PROFILE", profile)
    asked = []
    monkeypatch.setattr(bot, "inbound_ok", lambda *a: (asked.append(a), True)[1])
    _send([DOC])
    assert mailed == [] and asked == []
    [line] = [ln for ln in logged if ln.startswith("XDC SKIP")]
    head = "XDC SKIP msg 1001 #100: not a tap by Annotate's match"
    if profile == "public":
        assert line == head
        assert not any("a doc" in ln for ln in logged)
    else:
        assert line == head + ": " + json.dumps(DOC)[:70]


def test_a_registered_apps_update_reaches_seatmail_send_at_its_box(route, monkeypatch):
    monkeypatch.setattr(bot, "mail_in", REAL_MAIL_IN)
    monkeypatch.setattr(bot.dc_env, "MAILTO", "the-agents-own-box")     # whatever this host's is
    # a name of its own, which the header must carry
    monkeypatch.setattr(bot, "chat_channel", lambda *a: bot.Channel("chan", "", None))
    sent = []
    monkeypatch.setattr(bot.seatmail, "send", lambda to_, subject, body, **k: (
        sent.append((to_, k["headers"])), bot.seatmail.Sent(True, id="<1.2.3@example.org>"))[1])
    _send([NOTES])
    [(to_, headers)] = sent
    assert to_ == "pat", "the row's box, never the agent's"
    assert headers["X-Delta-Chat-App"] == "Annotate"
    assert headers["X-Delta-Chat-App-Msg-Id"] == "1001"


# --- mail_in's to ------------------------------------------------------------------------


@pytest.mark.parametrize("to", ["pat", None])
def test_mail_in_sends_to_the_box_it_is_given(monkeypatch, to):
    sent = []
    monkeypatch.setattr(bot, "PROFILE", None)
    monkeypatch.setattr(bot, "log", lambda *_: None)
    monkeypatch.setattr(bot.seatmail, "send", lambda to_, subject, body, **k: (
        sent.append(to_), bot.seatmail.Sent(True, id="<1.2.3@example.org>"))[1])
    kw = {"to": to} if to else {}
    bot.mail_in("webxdc", 7, "Annotate", "(tapped in the app) {}", kind="webxdc", **kw)
    assert sent == [to or bot.dc_env.MAILTO]


# --- one open: the file judged is the file parsed ------------------------------------------


def test_load_opens_once_and_never_stats_the_path(tmp_path, monkeypatch):
    path = _write(tmp_path / "apps.toml", GOOD)
    def no_stat(*a, **k):
        raise AssertionError("load stats the path")
    opened = []
    real_open = xdc_apps.os.open
    with monkeypatch.context() as m:    # undone before pytest's own teardown stats anything
        m.setattr(xdc_apps.os, "stat", no_stat)
        m.setattr(xdc_apps.os, "open", lambda *a, **k: (opened.append(a[0]), real_open(*a, **k))[1])
        rows, refused = _load(path)
    assert set(rows) == {"Annotate", "h5 settings"} and refused == []
    assert opened == [path]


def test_the_file_judged_is_the_file_parsed(tmp_path, monkeypatch):
    path = _write(tmp_path / "apps.toml", GOOD)
    other = _write(tmp_path / "other.toml", '[app.Swapped]\nmail = "x"\n')
    real_fstat = xdc_apps.os.fstat
    swapped = []
    def fstat(fd):
        st = real_fstat(fd)
        if not swapped:
            swapped.append(1)
            os.replace(other, path)
        return st
    monkeypatch.setattr(xdc_apps.os, "fstat", fstat)
    rows, _ = _load(path)
    assert swapped and set(rows) == {"Annotate", "h5 settings"}


def _load_in_thread(path):
    out = {}
    def run():
        try:
            out["rows"] = _load(path)
        except Exception as e:  # noqa: BLE001
            out["error"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive(), "load blocked"
    return out


def test_a_fifo_is_refused_and_does_not_block(tmp_path):
    path = tmp_path / "apps.toml"
    os.mkfifo(path, 0o600)
    out = _load_in_thread(path)
    assert isinstance(out.get("error"), xdc_apps.Refused)
    assert str(out["error"]) == "not a regular file"


def test_a_directory_is_refused(tmp_path):
    path = tmp_path / "apps.toml"
    path.mkdir(mode=0o700)
    with pytest.raises(xdc_apps.Refused, match="^not a regular file$"):
        _load(path)


def test_another_uids_file_is_refused_through_load(tmp_path, monkeypatch):
    path = _write(tmp_path / "apps.toml", GOOD)
    other = os.stat(path).st_uid + 1
    monkeypatch.setattr(xdc_apps.private_problem, "__defaults__", (lambda: other,))
    with pytest.raises(xdc_apps.Refused, match=f"owned by uid {other - 1}"):
        _load(path)


@pytest.mark.parametrize("mode", [0o620, 0o602, 0o622])
def test_a_writable_file_is_refused_through_load(tmp_path, mode):
    with pytest.raises(xdc_apps.Refused, match="lets group or other write it"):
        _load(_write(tmp_path / "apps.toml", GOOD, mode))


def test_load_closes_its_descriptor_every_way_out(tmp_path, monkeypatch):
    bad = tmp_path / "dir"
    bad.mkdir()
    cases = [(bad, xdc_apps.Refused), (_write(tmp_path / "w.toml", GOOD, 0o622), xdc_apps.Refused),
             (_write(tmp_path / "n.toml", "[[["), xdc_apps.Refused), (_write(tmp_path / "g.toml", GOOD), None)]
    real_open = xdc_apps.os.open
    opened = []

    def recording_open(*a, **k):
        fd = real_open(*a, **k)
        opened.append(fd)
        return fd
    for path, error in cases:
        opened.clear()
        with monkeypatch.context() as m:
            m.setattr(xdc_apps.os, "open", recording_open)
            if error:
                with pytest.raises(error):
                    _load(path)
            else:
                _load(path)
        [fd] = opened
        with pytest.raises(OSError):
            os.fstat(fd)


# --- a row's box ---------------------------------------------------------------------------


class Boxes:
    """A fake has_box: THERE is the set of boxes; ASKED lists each name asked."""

    def __init__(self, there=()):
        self.there, self.asked = set(there), []

    def __call__(self, name):
        self.asked.append(name)
        return name in self.there


ONE = '[app.Annotate]\nmail = "pat"\n\n[app.Plain]\nmail = "desk"\n'


def _boxed(path, boxes, clock):
    logged = []
    reg = xdc_apps.Registry(path, logged.append, bot.xdc_parse_match, clock, has_box=boxes)
    return reg, logged


def test_a_missing_box_is_said_at_load_and_the_row_stays(tmp_path):
    clock, boxes = Clock(), Boxes({"desk"})
    reg, logged = _boxed(_write(tmp_path / "apps.toml", ONE), boxes, clock)
    rows = reg.rows()
    assert set(rows) == {"Annotate", "Plain"}
    said = [ln for ln in logged if "no box" in ln]
    assert said == [("webxdc apps: app 'Annotate': no box 'pat' on this host; its updates are "
                     "dropped until there is one (looked for again each minute)")]
    assert sorted(boxes.asked) == ["desk", "pat"]
    assert reg.box_missing(rows["Annotate"]) is True
    assert reg.box_missing(rows["Plain"]) is False


def test_a_missing_box_is_looked_for_each_box_every_s_then_mended(tmp_path):
    clock, boxes = Clock(), Boxes()
    reg, logged = _boxed(_write(tmp_path / "apps.toml", ONE), boxes, clock)
    row = reg.rows()["Annotate"]
    boxes.asked.clear()
    for _ in range(3):
        clock.t += xdc_apps.BOX_EVERY_S / 4
        assert reg.box_missing(row) is True
    assert boxes.asked == []
    clock.t += xdc_apps.BOX_EVERY_S / 4
    assert reg.box_missing(row) is True
    assert boxes.asked == ["pat"]
    assert reg.box_missing(row) is True and boxes.asked == ["pat"]
    boxes.there.add("pat")
    clock.t += xdc_apps.BOX_EVERY_S
    assert reg.box_missing(row) is False
    assert boxes.asked == ["pat", "pat"]
    there = [ln for ln in logged if "is there now" in ln]
    assert there == ["webxdc apps: box 'pat' is there now: app 'Annotate' is mailed again"]
    for _ in range(3):
        clock.t += xdc_apps.BOX_EVERY_S * 2
        assert reg.box_missing(row) is False
    assert boxes.asked == ["pat", "pat"]
    assert len([ln for ln in logged if "is there now" in ln]) == 1


def test_no_has_box_is_never_missing(tmp_path):
    clock = Clock()
    reg, logged = _registry(_write(tmp_path / "apps.toml", ONE), clock)
    row = reg.rows()["Annotate"]
    clock.t += xdc_apps.BOX_EVERY_S * 2
    assert reg.box_missing(row) is False
    assert not any("no box" in ln or "there now" in ln for ln in logged)


def test_a_has_box_that_raises_is_not_missing(tmp_path):
    asked = []
    def broken(name):
        asked.append(name)
        raise RuntimeError("cannot say")
    reg, logged = _boxed(_write(tmp_path / "apps.toml", ONE), broken, Clock())
    row = reg.rows()["Annotate"]
    assert asked and reg.box_missing(row) is False
    assert not any("no box" in ln for ln in logged)


def test_two_rows_on_one_box_ask_once_and_both_are_said(tmp_path):
    boxes = Boxes()
    text = '[app.A]\nmail = "pat"\n\n[app.B]\nmail = "pat"\n'
    reg, logged = _boxed(_write(tmp_path / "apps.toml", text), boxes, Clock())
    rows = reg.rows()
    assert boxes.asked == ["pat"]
    assert len([ln for ln in logged if "no box 'pat'" in ln]) == 2
    assert reg.box_missing(rows["A"]) and reg.box_missing(rows["B"])


def test_a_changed_file_asks_afresh(tmp_path):
    clock, boxes = Clock(), Boxes({"pat", "desk"})
    path = _write(tmp_path / "apps.toml", ONE)
    reg, logged = _boxed(path, boxes, clock)
    reg.rows()
    assert sorted(boxes.asked) == ["desk", "pat"]
    boxes.there.discard("pat")
    _write(path, ONE + '\n[app.More]\nmail = "desk"\n')
    os.utime(path, ns=(1, 1))
    clock.t += xdc_apps.STAT_EVERY_S + 0.1
    rows = reg.rows()
    assert "More" in rows
    assert sorted(boxes.asked) == ["desk", "desk", "pat", "pat"]
    assert reg.box_missing(rows["Annotate"]) is True
    assert len([ln for ln in logged if "no box 'pat'" in ln]) == 1


# --- a boxless app, through bot.xdc_update -------------------------------------------------


def test_a_boxless_apps_updates_are_dropped_counted_then_mailed(route, monkeypatch, tmp_path):
    mailed, logged = route
    clock, boxes = Clock(), Boxes({"desk"})
    reg = xdc_apps.Registry(bot.XDC_APPS.path, logged.append, bot.xdc_parse_match, clock, has_box=boxes)
    monkeypatch.setattr(bot, "XDC_APPS", reg)
    monkeypatch.setattr(bot, "XDC_BOXLESS", {"dropped": 0})
    monkeypatch.setattr(bot, "_SAID_AT", {})
    xdc_in = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xdc_in)
    msg = _send([NOTES, NOTES])
    assert mailed == [] and not xdc_in.exists()
    assert bot.XDC_BOXLESS["dropped"] == 2
    said = [ln for ln in logged if "is not on this host" in ln]
    assert said == [("XDC msg 1001: app Annotate's box 'pat' is not on this host; the update is "
                     "dropped (1 this run; said once a minute)")]
    boxes.there.add("pat")
    clock.t += xdc_apps.BOX_EVERY_S
    msg.updates.append({"serial": 102, "payload": NOTES, "info": ""})
    bot.xdc_update(FakeAccount(msg), Event(1001, 102))
    [(_, kw)] = mailed
    assert kw["to"] == "pat"
    assert bot.XDC_BOXLESS["dropped"] == 2 and not xdc_in.exists()


# --- say_every -----------------------------------------------------------------------------


def test_say_every_logs_once_within_the_time_by_key(monkeypatch):
    logged = []
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "_SAID_AT", {})
    assert bot.say_every("a", 60, "one", now=100.0) is True
    assert bot.say_every("a", 60, "two", now=159.0) is False
    assert bot.say_every("b", 60, "other", now=159.0) is True
    assert bot.say_every("a", 60, "three", now=160.0) is True
    assert bot.say_every("a", 60, "four", now=161.0) is False
    assert logged == ["one", "other", "three"]


def test_say_every_reads_the_monotonic_clock(monkeypatch):
    logged = []
    t = [500.0]
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "_SAID_AT", {})
    monkeypatch.setattr(bot.time, "monotonic", lambda: t[0])
    assert bot.say_every("k", 10, "x") is True
    t[0] += 5
    assert bot.say_every("k", 10, "x") is False
    t[0] += 5
    assert bot.say_every("k", 10, "x") is True
    assert logged == ["x", "x"]


# --- a file row ----------------------------------------------------------------------------


def _file_row(tmp_path, body, name="Tally", extra=""):
    text = f'[app.{name}]\n{body}\n\n[app.Good]\nmail = "pat"\n{extra}'
    return _write(tmp_path / "apps.toml", text)


def test_a_file_row_loads(tmp_path):
    out = tmp_path / "tally.jsonl"
    rows, refused = _load(_file_row(tmp_path, f'file = "{out}"'))
    assert refused == []
    row = rows["Tally"]
    assert row.file == out and row.mail is None and row.match == ()
    assert row.max_bytes == xdc_apps.FILE_MAX_BYTES == 8 * 1024 * 1024
    assert rows["Good"] == xdc_apps.Row("Good", "pat", ())
    assert rows["Good"].file is None


def test_a_file_rows_max_bytes_is_read(tmp_path):
    rows, refused = _load(_file_row(tmp_path, f'file = "{tmp_path / "t.jsonl"}"\nmax_bytes = 100'))
    assert refused == [] and rows["Tally"].max_bytes == 100


def test_a_file_rows_tilde_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    rows, refused = _load(_file_row(tmp_path, 'file = "~/tally.jsonl"'))
    assert refused == [] and rows["Tally"].file == tmp_path / "home" / "tally.jsonl"
    assert rows["Tally"].file.is_absolute()


def test_a_mail_row_still_builds_positionally():
    row = xdc_apps.Row("Annotate", "pat", (("type", "notes"),))
    assert row.mail == "pat" and row.file is None and row.max_bytes == xdc_apps.FILE_MAX_BYTES


@pytest.mark.parametrize("body, why", [
    ('mail = "x"\nfile = "/tmp/a.jsonl"', "both mail and file"),
    ('match = "a=b"', "no mail and no file"),
    ('file = 7', "is not a path"),
    ('file = ""', "is not a path"),
    ('file = "a.jsonl"', "not an absolute path"),
    ('file = "~nosuchuser-xyz/a.jsonl"', "not an absolute path"),
    ('mail = "x"\nmax_bytes = 10', "max_bytes on a mail row"),
    ('file = "/tmp/a.jsonl"\nmax_bytes = 0', "max_bytes 0"),
    ('file = "/tmp/a.jsonl"\nmax_bytes = -1', "max_bytes -1"),
    ('file = "/tmp/a.jsonl"\nmax_bytes = true', "max_bytes True"),
    ('file = "/tmp/a.jsonl"\nmax_bytes = 1.5', "max_bytes 1.5"),
    ('file = "/tmp/a.jsonl"\nmax_bytes = "10"', "max_bytes '10'"),
    ('file = "/tmp/a.jsonl"\nfrom = "me"', "unknown key from"),
])
def test_each_file_row_refusal_leaves_the_other_row(tmp_path, body, why):
    rows, refused = _load(_file_row(tmp_path, body, name="Bad"))
    assert list(rows) == ["Good"]
    [line] = refused
    assert line.startswith("app 'Bad' refused: ") and why in line


def test_a_symlinked_file_is_refused_at_load(tmp_path):
    target = tmp_path / "target.jsonl"
    target.write_text("")
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    rows, refused = _load(_file_row(tmp_path, f'file = "{link}"', name="Bad"))
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "symlink" in line


def test_a_dangling_symlink_is_refused_at_load(tmp_path):
    link = tmp_path / "link.jsonl"
    link.symlink_to(tmp_path / "nowhere.jsonl")
    rows, refused = _load(_file_row(tmp_path, f'file = "{link}"', name="Bad"))
    assert list(rows) == ["Good"] and "symlink" in refused[0]


def _reserved_case(tmp_path, how):
    xin = tmp_path / "taps" / "xdc-in.jsonl"
    xin.parent.mkdir()
    xin.write_text("")
    if how == "own":
        named = xin
    elif how == "hardlink":
        named = tmp_path / "other.jsonl"
        os.link(xin, named)
    else:
        (tmp_path / "taps" / "sub").mkdir()
        named = f"{tmp_path}/taps/sub/../xdc-in.jsonl"
    return xin, named


@pytest.mark.parametrize("how", ["own", "hardlink", "dotdot"])
def test_a_reserved_file_is_refused(tmp_path, how):
    xin, named = _reserved_case(tmp_path, how)
    rows, refused = xdc_apps.load(_file_row(tmp_path, f'file = "{named}"', name="Bad"),
                                  bot.xdc_parse_match, reserved=(("DC_XDC_IN", xin),),
                                  same_file=bot.xdc_same_file)
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "DC_XDC_IN" in line


def test_a_hard_link_is_not_caught_without_same_file(tmp_path):
    """The hard link row above fails only because same_file is asked: abspath alone lets it by."""
    xin, named = _reserved_case(tmp_path, "hardlink")
    rows, refused = xdc_apps.load(_file_row(tmp_path, f'file = "{named}"'),
                                  bot.xdc_parse_match, reserved=(("DC_XDC_IN", xin),))
    assert refused == [] and "Tally" in rows


def test_with_no_same_file_a_reserved_absolute_path_is_refused(tmp_path):
    xin = tmp_path / "xdc-rt-in.jsonl"     # never made: abspath needs no file
    rows, refused = xdc_apps.load(_file_row(tmp_path, f'file = "{xin}"', name="Bad"),
                                  bot.xdc_parse_match, reserved=(("DC_XDC_RT_IN", xin),))
    assert list(rows) == ["Good"]
    assert len(refused) == 1 and "'Bad'" in refused[0] and "DC_XDC_RT_IN" in refused[0]


def test_two_rows_on_one_file_keep_the_first(tmp_path):
    out = tmp_path / "t.jsonl"
    text = f'[app.First]\nfile = "{out}"\n\n[app.Second]\nfile = "{tmp_path}/x/../t.jsonl"\n'
    rows, refused = xdc_apps.load(_write(tmp_path / "apps.toml", text), bot.xdc_parse_match,
                                  same_file=bot.xdc_same_file)
    assert list(rows) == ["First"] and rows["First"].file == out
    [line] = refused
    assert line.startswith("app 'Second' refused: ") and "'First'" in line


def test_two_rows_on_one_file_by_abspath(tmp_path):
    out = tmp_path / "t.jsonl"
    text = f'[app.First]\nfile = "{out}"\n\n[app.Second]\nfile = "{out}"\n'
    rows, refused = _load(_write(tmp_path / "apps.toml", text))
    assert list(rows) == ["First"] and len(refused) == 1 and "'Second'" in refused[0]


def _bot_registry(path, logged):
    return xdc_apps.Registry(path, logged.append, bot.xdc_parse_match, Clock(),
                             reserved=bot.xdc_reserved(), same_file=bot.xdc_same_file)


@pytest.mark.parametrize("which", ["DC_XDC_IN", "DC_XDC_RT_IN", "clash"])
def test_the_bots_registry_refuses_the_reserved_files(tmp_path, monkeypatch, which):
    xin, rt = tmp_path / "xdc-in.jsonl", tmp_path / "xdc-rt-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    monkeypatch.setattr(bot, "XDC_RT_IN", None if which == "clash" else rt)
    monkeypatch.setattr(bot, "XDC_RT_IN_CLASH", rt if which == "clash" else None)
    assert bot.xdc_reserved() == (("DC_XDC_IN", xin), ("DC_XDC_RT_IN", rt))
    named = xin if which == "DC_XDC_IN" else rt
    logged = []
    reg = _bot_registry(_file_row(tmp_path, f'file = "{named}"', name="Bad"), logged)
    assert list(reg.rows()) == ["Good"]
    label = "DC_XDC_IN" if which == "DC_XDC_IN" else "DC_XDC_RT_IN"
    [line] = [ln for ln in logged if "refused" in ln]
    assert "'Bad'" in line and f"{label}'s file" in line


def test_xdc_reserved_leaves_out_unset_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(bot, "XDC_IN", None)
    monkeypatch.setattr(bot, "XDC_RT_IN", None)
    monkeypatch.setattr(bot, "XDC_RT_IN_CLASH", None)
    assert bot.xdc_reserved() == ()
    monkeypatch.setattr(bot, "XDC_RT_IN", tmp_path / "rt.jsonl")
    assert bot.xdc_reserved() == (("DC_XDC_RT_IN", tmp_path / "rt.jsonl"),)


def test_the_module_registry_has_the_reserved_pairs():
    assert bot.XDC_APPS.reserved == bot.xdc_reserved()
    assert bot.XDC_APPS.same_file is bot.xdc_same_file


def test_the_bots_own_registry_looks_for_boxes_by_sessionmail(monkeypatch):
    """The module's own XDC_APPS, not a test's: built with xdc_has_box, which asks seat.has_box."""
    assert bot.XDC_APPS.has_box is bot.xdc_has_box
    asked = []
    monkeypatch.setattr(bot.seat, "has_box",
                        lambda env, shell, name, timeout=None: (asked.append((env, shell, name, timeout)), False)[1])
    assert bot.xdc_has_box("pat") is False
    assert asked == [(os.environ, os.environ, "pat", 2.0)]
    monkeypatch.setattr(bot.seat, "has_box", lambda env, shell, name, timeout=None: True)
    assert bot.xdc_has_box("pat") is True


def test_the_bots_box_question_gives_message_two_seconds_not_fifteen(monkeypatch):
    """xdc_has_box runs on the event thread: the real seat.has_box runs `message path` with
    the bot's own 2 s, and a `message` that hangs past it leaves the box there, never missing."""
    ran = []

    def run(argv, env, timeout):
        ran.append((argv[1:], timeout))
        return subprocess.CompletedProcess(argv, 2, "", "no box")
    monkeypatch.setattr(bot.seat.seatmail, "resolve_message", lambda env: "/x/message")
    monkeypatch.setattr(bot.seat, "tool_env", lambda shell, exe: {})
    monkeypatch.setattr(bot.seat, "_run", run)
    assert bot.XDC_BOX_TIMEOUT_S == 2.0 < bot.seat.PAGE_TIMEOUT_S
    assert bot.xdc_has_box("pat") is False
    assert ran == [(["path", "pat"], 2.0)]

    def hangs(argv, env, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)
    monkeypatch.setattr(bot.seat, "_run", hangs)
    assert bot.xdc_has_box("pat") is True


def test_the_bots_own_registry_is_built_with_the_reserved_files(tmp_path):
    """A fresh process with DC_XDC_IN set: in this one both sides of the row above are empty."""
    xin = tmp_path / "in.jsonl"
    r = subprocess.run([sys.executable, "-c", "from sessionphone.bridge import bot; print(bot.XDC_APPS.reserved)"],
                       env={**os.environ, "DC_XDC_IN": str(xin)}, capture_output=True, text=True, timeout=120,
                       check=False)
    assert r.returncode == 0, r.stderr[-500:]
    assert "DC_XDC_IN" in r.stdout and str(xin) in r.stdout


def test_a_reload_forgets_the_boxes_the_last_load_found_missing(tmp_path):
    clock, boxes = Clock(), Boxes({"desk"})
    path = _write(tmp_path / "apps.toml", ONE)
    reg, _ = _boxed(path, boxes, clock)
    assert reg.box_missing(reg.rows()["Annotate"]) is True
    boxes.there.add("pat")
    _write(path, ONE + '\n[app.More]\nmail = "desk"\n')
    os.utime(path, ns=(1, 1))
    clock.t += xdc_apps.STAT_EVERY_S + 0.1      # far less than BOX_EVERY_S
    rows = reg.rows()
    assert "More" in rows
    assert reg.box_missing(rows["Annotate"]) is False, "asked afresh at the load, and there now"


def test_box_missing_is_false_for_a_file_row_and_has_box_not_asked(tmp_path):
    boxes = Boxes()     # no box is there
    text = f'[app.Tally]\nfile = "{tmp_path / "t.jsonl"}"\n'
    reg, logged = _boxed(_write(tmp_path / "apps.toml", text), boxes, Clock())
    row = reg.rows()["Tally"]
    assert boxes.asked == [] and reg.box_missing(row) is False and boxes.asked == []
    assert not any("no box" in ln for ln in logged)


# --- a file row, through bot.xdc_update ----------------------------------------------------


@pytest.fixture
def file_route(route, monkeypatch, tmp_path):
    """route, with Annotate a file row (match type=notes) on out/annotate.jsonl."""
    mailed, logged = route
    out = tmp_path / "out" / "annotate.jsonl"
    path = _write(tmp_path / "files.toml",
                  f'[app.Annotate]\nfile = "{out}"\nmatch = "type=notes"\nmax_bytes = 100000\n')
    monkeypatch.setattr(bot, "XDC_APPS", xdc_apps.Registry(path, logged.append, bot.xdc_parse_match,
                                                           same_file=bot.xdc_same_file))
    monkeypatch.setattr(bot, "XDC_ROW_FILE", {"full": 0, "failed": 0})
    monkeypatch.setattr(bot, "_SAID_AT", {})
    return mailed, logged, out


@pytest.mark.parametrize("info", ["", "Ann tapped"])
def test_a_file_rows_update_is_one_line_and_no_mail(file_route, monkeypatch, tmp_path, info):
    mailed, logged, out = file_route
    xin = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    msg = FakeMessage([{"serial": 100, "payload": NOTES, "info": info}])
    bot.xdc_update(FakeAccount(msg), Event(1001, 100))
    assert mailed == [] and not xin.exists()
    [rec] = _lines(out)
    keys = ["ts", "msg_id", "serial", "payload", "chat_id"] + (["info"] if info else []) + ["app"]
    assert list(rec) == keys
    assert rec["msg_id"] == 1001 and rec["serial"] == 100 and rec["payload"] == NOTES
    assert rec["chat_id"] == 7 and rec["app"] == "Annotate"
    if info:
        assert rec["info"] == info
    assert os.stat(out).st_mode & 0o777 == 0o600
    assert f"XDC APP Annotate msg 1001 serial 100 -> {out}" in logged


def test_a_file_rows_match_applies(file_route):
    mailed, logged, out = file_route
    _send([NOTES, DOC, ACK])
    assert [r["payload"] for r in _lines(out)] == [NOTES] and mailed == []
    assert sum("not a tap by Annotate's match" in ln for ln in logged) == 2


@pytest.mark.parametrize("ok", [False, True])
def test_the_public_profile_gates_a_file_row(file_route, monkeypatch, ok):
    mailed, _, out = file_route
    monkeypatch.setattr(bot, "PROFILE", "public")
    asked = []
    monkeypatch.setattr(bot, "inbound_ok", lambda acc, chat_id, kind: (asked.append(kind), ok)[1])
    _send([NOTES])
    assert asked == ["webxdc"] and mailed == []
    assert len(_lines(out)) == (1 if ok else 0)


def _line_len(mid, serial, payload, chat_id, name):
    rec = bot.xdc_record(mid, serial, payload, chat_id)
    rec["app"] = name
    return len((json.dumps(rec) + "\n").encode("utf-8"))


def _capped_route(file_route, monkeypatch, tmp_path, cap):
    mailed, logged, out = file_route
    path = _write(tmp_path / "capped.toml", f'[app.Annotate]\nfile = "{out}"\nmax_bytes = {cap}\n')
    monkeypatch.setattr(bot, "XDC_APPS", xdc_apps.Registry(path, logged.append, bot.xdc_parse_match))
    return mailed, logged, out


def test_a_line_ending_exactly_at_the_cap_is_written_the_next_dropped(file_route, monkeypatch, tmp_path):
    one = _line_len(1001, 100, NOTES, 7, "Annotate")
    assert one == _line_len(1001, 101, NOTES, 7, "Annotate")     # same width serials
    mailed, logged, out = _capped_route(file_route, monkeypatch, tmp_path, 2 * one)
    xin = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    _send([NOTES, NOTES, NOTES, NOTES])
    assert [r["serial"] for r in _lines(out)] == [100, 101]
    assert os.path.getsize(out) == 2 * one
    assert bot.XDC_ROW_FILE == {"full": 2, "failed": 0}
    said = [ln for ln in logged if "at its cap" in ln]
    assert len(said) == 1
    assert "Annotate" in said[0] and str(out) in said[0] and str(2 * one) in said[0]
    assert "(1 this run" in said[0] and said[0].endswith("said once a minute)")
    assert mailed == [] and not xin.exists()


def test_a_line_that_would_pass_the_cap_leaves_the_file_as_it_was(file_route, monkeypatch, tmp_path):
    one = _line_len(1001, 100, NOTES, 7, "Annotate")
    mailed, _, out = _capped_route(file_route, monkeypatch, tmp_path, one + 5)
    out.parent.mkdir(parents=True)
    out.write_bytes(b"x" * 6)
    _send([NOTES])
    assert out.read_bytes() == b"x" * 6 and bot.XDC_ROW_FILE["full"] == 1 and mailed == []
    out.write_bytes(b"x" * 5)       # now it ends exactly at the cap
    _send([NOTES], first=101, msg=None)
    assert os.path.getsize(out) == one + 5 and bot.XDC_ROW_FILE["full"] == 1


def test_a_symlink_put_there_after_the_load_is_not_written_through(file_route, monkeypatch, tmp_path):
    mailed, logged, out = file_route
    xin = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    assert bot.XDC_APPS.row("Annotate").file == out     # loaded while out is no link
    target = tmp_path / "target.txt"
    target.write_text("keep\n")
    out.parent.mkdir(parents=True)
    out.symlink_to(target)
    _send([NOTES])
    assert target.read_text() == "keep\n"
    assert bot.XDC_ROW_FILE == {"full": 0, "failed": 1}
    [line] = [ln for ln in logged if "FAILED" in ln]
    assert line.startswith(f"XDC APP Annotate write to {out} FAILED, tap msg 1001 #100 lost")
    assert mailed == [] and not xin.exists()


def _in_thread(fn, wait=5):
    """Run FN in a thread; fail if it is still running after WAIT seconds."""
    out = {}

    def run():
        try:
            out["value"] = fn()
        except Exception as e:  # noqa: BLE001 - handed back to the row
            out["error"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(wait)
    assert not t.is_alive(), "it blocked"
    return out


@pytest.mark.parametrize("what", ["fifo", "folder"])
def test_a_file_that_is_there_and_not_regular_is_refused_at_load(tmp_path, what):
    out = tmp_path / "out.jsonl"
    os.mkfifo(out, 0o600) if what == "fifo" else out.mkdir()
    path = _write(tmp_path / "apps.toml", f'[app.Bad]\nfile = "{out}"\n\n[app.Good]\nmail = "pat"\n')
    got = _in_thread(lambda: _load(path))
    rows, refused = got["value"]
    assert list(rows) == ["Good"]
    assert refused == [f"app 'Bad' refused: file {str(out)!r} is not a regular file"]


@pytest.mark.parametrize("reader", [False, True])
def test_a_fifo_put_there_after_the_load_is_not_written_to_and_does_not_block(file_route, reader):
    mailed, logged, out = file_route
    assert bot.XDC_APPS.row("Annotate").file == out     # loaded while nothing is there
    out.parent.mkdir(parents=True)
    os.mkfifo(out, 0o600)
    # with a reader the open itself succeeds: only the fstat keeps the line out
    rfd = os.open(out, os.O_RDONLY | os.O_NONBLOCK) if reader else None
    try:
        got = _in_thread(lambda: _send([NOTES]))
        assert "error" not in got, got
        if reader:
            try:
                data = os.read(rfd, 4096)
            except BlockingIOError:
                data = b""
            assert data == b"", "nothing went into the FIFO"
    finally:
        if rfd is not None:
            os.close(rfd)
    assert bot.XDC_ROW_FILE == {"full": 0, "failed": 1}
    [line] = [ln for ln in logged if "FAILED" in ln]
    assert line.startswith(f"XDC APP Annotate write to {out} FAILED, tap msg 1001 #100 lost")
    assert mailed == []


def test_xdc_append_by_default_follows_a_symlink_and_has_no_cap(tmp_path):
    target = tmp_path / "target.jsonl"
    target.write_text("x" * 50 + "\n")
    link = tmp_path / "xdc-in.jsonl"
    link.symlink_to(target)
    bot.xdc_append(link, {"a": 1})
    assert target.read_text() == "x" * 50 + "\n" + json.dumps({"a": 1}) + "\n"
    assert link.is_symlink()


def test_xdc_append_with_a_cap_raises_xdc_full(tmp_path):
    path = tmp_path / "f.jsonl"
    line = json.dumps({"a": 1}) + "\n"
    bot.xdc_append(path, {"a": 1}, max_bytes=len(line))
    with pytest.raises(bot.XdcFull):
        bot.xdc_append(path, {"a": 1}, max_bytes=2 * len(line) - 1)
    assert path.read_text() == line
    assert issubclass(bot.XdcFull, OSError)


def test_xdc_in_write_lines_carry_no_app(route, monkeypatch, tmp_path):
    xin = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    _send([NOTES], info={"name": "Other", "isAppSender": True})
    [rec] = _lines(xin)
    assert "app" not in rec and list(rec) == ["ts", "msg_id", "serial", "payload", "chat_id"]


# --- the file row mended: a look that fails, a NUL, case, owner, the registry's own -------


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches a folder of mode 000")
def test_a_file_under_a_folder_with_no_search_bit_is_refused_as_a_row(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    path = _file_row(tmp_path, f'file = "{locked / "t.jsonl"}"', name="Bad")
    os.chmod(locked, 0)
    try:
        rows, refused = _load(path)
    finally:
        os.chmod(locked, 0o700)
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "cannot be looked at (PermissionError" in line


def test_a_file_name_of_300_bytes_is_refused_as_a_row(tmp_path):
    rows, refused = _load(_file_row(tmp_path, f'file = "{tmp_path / ("a" * 300)}"', name="Bad"))
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "cannot be looked at (OSError" in line


@pytest.mark.parametrize("named", ["/abs/a\\u0000b", "~x\\u0000/y"])
@pytest.mark.parametrize("reserved", [True, False])
def test_a_nul_in_file_is_refused_as_a_row(tmp_path, named, reserved):
    res = (("DC_XDC_IN", tmp_path / "in.jsonl"),) if reserved else ()
    rows, refused = xdc_apps.load(_file_row(tmp_path, f'file = "{named}"', name="Bad"),
                                  bot.xdc_parse_match, reserved=res, same_file=bot.xdc_same_file)
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "NUL" in line


def test_rows_never_raises_whatever_load_does(tmp_path, monkeypatch):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    real = xdc_apps.load

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(xdc_apps, "load", boom)
    reg, logged = _registry(path, clock)
    for _ in range(3):
        assert reg.rows() == {}
        clock.t += xdc_apps.STAT_EVERY_S
    [line] = [ln for ln in logged if "REFUSED" in ln]
    assert "RuntimeError" in line and line.endswith("no app is registered")

    monkeypatch.setattr(xdc_apps, "load", real)
    reg, logged = _registry(path, clock)
    good = reg.rows()
    assert "Annotate" in good
    monkeypatch.setattr(xdc_apps, "load", boom)
    os.utime(path, ns=(1, 1))
    clock.t += xdc_apps.STAT_EVERY_S
    assert reg.rows() == good
    assert any("REFUSED" in ln and "RuntimeError" in ln for ln in logged)
    monkeypatch.setattr(xdc_apps, "load", real)
    before = len([ln for ln in logged if "registered from" in ln])
    clock.t += xdc_apps.STAT_EVERY_S
    assert reg.rows() == good
    assert len([ln for ln in logged if "registered from" in ln]) == before + 1


def _row(path, name="Tally", cap=xdc_apps.FILE_MAX_BYTES):
    return xdc_apps.Row(name, None, (), path, cap)


@pytest.fixture
def row_write(monkeypatch):
    logged = []
    monkeypatch.setattr(bot, "log", logged.append)
    monkeypatch.setattr(bot, "XDC_ROW_FILE", {"full": 0, "failed": 0})
    monkeypatch.setattr(bot, "_SAID_AT", {})
    return logged


def test_a_value_error_from_the_write_is_counted_and_logged(tmp_path, monkeypatch, row_write):
    def bad(*a, **k):
        raise ValueError("embedded null byte")

    monkeypatch.setattr(bot, "xdc_append", bad)
    bot.xdc_row_write(_row(tmp_path / "t.jsonl"), 1001, 100, NOTES)
    assert bot.XDC_ROW_FILE == {"full": 0, "failed": 1}
    [line] = row_write
    assert "FAILED" in line and "embedded null byte" in line


def test_a_row_differing_from_a_reserved_file_only_in_case_is_refused(tmp_path):
    xin = tmp_path / "in" / "Taps.jsonl"
    rows, refused = xdc_apps.load(_file_row(tmp_path, f'file = "{tmp_path / "in" / "taps.jsonl"}"', name="Bad"),
                                  bot.xdc_parse_match, reserved=(("DC_XDC_IN", xin),),
                                  same_file=bot.xdc_same_file)
    assert list(rows) == ["Good"] and not xin.exists()
    [line] = refused
    assert "'Bad'" in line and "DC_XDC_IN's file" in line


def test_two_rows_differing_only_in_case_keep_the_first(tmp_path):
    text = f'[app.First]\nfile = "{tmp_path / "Two.jsonl"}"\n\n[app.Second]\nfile = "{tmp_path / "two.jsonl"}"\n'
    rows, refused = xdc_apps.load(_write(tmp_path / "apps.toml", text), bot.xdc_parse_match,
                                  same_file=bot.xdc_same_file)
    assert list(rows) == ["First"]
    [line] = refused
    assert line.startswith("app 'Second' refused: ") and "app 'First'" in line


def test_a_row_on_the_registrys_own_file_is_refused(tmp_path):
    path = tmp_path / "apps.toml"
    _file_row(tmp_path, f'file = "{path}"', name="Bad")
    rows, refused = xdc_apps.load(path, bot.xdc_parse_match, reserved=())
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and "DC_XDC_APPS's file" in line


def test_a_file_another_uid_owns_is_refused_at_load(tmp_path, monkeypatch):
    out = tmp_path / "t.jsonl"
    out.write_text("")
    path = _file_row(tmp_path, f'file = "{out}"', name="Bad")
    me = os.geteuid()
    monkeypatch.setattr(xdc_apps.os, "geteuid", lambda: me + 1)
    rows, refused = _load(path)
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and f"is owned by uid {me}, not {me + 1}" in line


def test_a_file_another_uid_owns_is_not_written_with_nofollow(tmp_path, monkeypatch):
    out = tmp_path / "t.jsonl"
    out.write_bytes(b"old\n")
    me = os.geteuid()
    monkeypatch.setattr(bot.os, "geteuid", lambda: me + 1)
    with pytest.raises(OSError, match="is owned by uid"):
        bot.xdc_append(out, {"a": 1}, nofollow=True)
    assert out.read_bytes() == b"old\n"
    bot.xdc_append(out, {"a": 1})
    assert out.read_bytes() == b"old\n" + (json.dumps({"a": 1}) + "\n").encode()


def test_a_line_over_the_cap_by_itself_makes_no_file_and_no_folder(tmp_path, row_write):
    out = tmp_path / "d" / "t.jsonl"
    n = len((json.dumps({"a": 1}) + "\n").encode())
    with pytest.raises(bot.XdcFull) as e:
        bot.xdc_append(out, {"a": 1}, nofollow=True, max_bytes=n - 1)
    assert e.value.line == n and e.value.size is None
    assert not out.exists() and not out.parent.exists()
    one = _line_len(1001, 100, NOTES, None, "Tally")
    bot.xdc_row_write(_row(out, cap=one - 1), 1001, 100, NOTES)
    assert not out.exists() and not out.parent.exists()
    [line] = row_write
    assert line == (f"XDC APP Tally: a line of {one} bytes is over {out}'s cap of {one - 1} bytes "
                    f"by itself; msg 1001 serial 100 dropped (1 this run; said once a minute)")


def test_the_bots_registry_refuses_a_hard_link_of_a_row_or_a_reserved_file(tmp_path, monkeypatch):
    first, second = tmp_path / "first.jsonl", tmp_path / "second.jsonl"
    first.write_text("")
    os.link(first, second)
    xin = tmp_path / "xdc-in.jsonl"
    monkeypatch.setattr(bot, "XDC_IN", xin)
    monkeypatch.setattr(bot, "XDC_RT_IN", None)
    monkeypatch.setattr(bot, "XDC_RT_IN_CLASH", None)
    text = f'[app.First]\nfile = "{first}"\n\n[app.Second]\nfile = "{second}"\n'
    logged = []
    reg = _bot_registry(_write(tmp_path / "apps.toml", text), logged)
    assert list(reg.rows()) == ["First"]
    [line] = [ln for ln in logged if "refused" in ln]
    assert "'Second'" in line and "app 'First'" in line

    xin.write_text("")
    link = tmp_path / "in-link.jsonl"
    os.link(xin, link)
    logged = []
    reg = _bot_registry(_file_row(tmp_path, f'file = "{link}"', name="Bad"), logged)
    assert list(reg.rows()) == ["Good"]
    [line] = [ln for ln in logged if "refused" in ln]
    assert "'Bad'" in line and "DC_XDC_IN's file" in line


def test_two_full_files_are_said_each_once_a_minute(tmp_path, monkeypatch, row_write):
    t = [500.0]
    monkeypatch.setattr(bot.time, "monotonic", lambda: t[0])
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_bytes(b"x" * 10)
    b.write_bytes(b"x" * 10)
    cap = _line_len(1001, 100, NOTES, None, "A") + 9     # a line fits by itself; with the 10 held it does not
    bot.xdc_row_write(_row(a, "A", cap), 1001, 100, NOTES)
    t[0] += 10
    bot.xdc_row_write(_row(b, "B", cap), 1002, 100, NOTES)
    t[0] += 10
    bot.xdc_row_write(_row(a, "A", cap), 1001, 101, NOTES)
    full = [ln for ln in row_write if "at its cap" in ln]
    assert len(full) == 2 and str(a) in full[0] and str(b) in full[1]
    assert bot.XDC_ROW_FILE["full"] == 3
    assert a.read_bytes() == b"x" * 10 and b.read_bytes() == b"x" * 10


def test_xdc_in_write_follows_a_symlink_and_asks_no_cap(tmp_path, monkeypatch):
    target = tmp_path / "target.jsonl"
    target.write_text("")
    link = tmp_path / "xdc-in.jsonl"
    link.symlink_to(target)
    monkeypatch.setattr(bot, "XDC_IN", link)
    monkeypatch.setattr(bot, "log", lambda m: None)
    bot.xdc_in_write(1001, 100, NOTES)
    [rec] = _lines(target)
    assert rec["payload"] == NOTES and link.is_symlink()
    calls = []
    monkeypatch.setattr(bot, "xdc_append", lambda path, rec, **kw: calls.append((path, kw)))
    bot.xdc_in_write(1001, 101, NOTES)
    assert calls == [(link, {})]


def test_a_refused_reload_keeps_a_missing_box_and_does_not_ask_again(tmp_path):
    clock, boxes = Clock(), Boxes({"desk"})
    path = _write(tmp_path / "apps.toml", ONE)
    reg, logged = _boxed(path, boxes, clock)
    rows = reg.rows()
    assert reg.box_missing(rows["Annotate"]) is True
    asked = list(boxes.asked)
    _write(path, "not toml [[[")
    clock.t += xdc_apps.STAT_EVERY_S
    assert reg.rows() == rows
    assert any("REFUSED" in ln for ln in logged)
    assert reg.box_missing(rows["Annotate"]) is True
    assert boxes.asked == asked


def test_two_missing_boxes_are_each_said_once_a_minute(route, monkeypatch):
    mailed, logged = route
    reg = xdc_apps.Registry(bot.XDC_APPS.path, logged.append, bot.xdc_parse_match, Clock(), has_box=Boxes())
    monkeypatch.setattr(bot, "XDC_APPS", reg)
    monkeypatch.setattr(bot, "XDC_BOXLESS", {"dropped": 0})
    monkeypatch.setattr(bot, "_SAID_AT", {})
    _send([NOTES], mid=1001)
    _send([NOTES], info={"name": "Plain", "isAppSender": True}, mid=1002)
    said = [ln for ln in logged if "is not on this host" in ln]
    assert len(said) == 2 and "'pat'" in said[0] and "'desk'" in said[1]
    assert bot.XDC_BOXLESS["dropped"] == 2 and mailed == []


# --- not-a-directory, a NUL in xdc_same_file, the sizes said ---


def test_a_file_where_a_folder_should_be_loads_and_its_write_fails_counted(tmp_path, row_write):
    (tmp_path / "plain").write_text("")
    out = tmp_path / "plain" / "t.jsonl"
    rows, refused = _load(_file_row(tmp_path, f'file = "{out}"'))
    assert refused == [] and rows["Tally"].file == out
    bot.xdc_row_write(rows["Tally"], 1001, 100, NOTES)
    assert bot.XDC_ROW_FILE == {"full": 0, "failed": 1}
    [line] = row_write
    assert "FAILED" in line and (tmp_path / "plain").read_text() == ""


def test_xdc_same_file_with_a_nul_in_a_path_does_not_raise(tmp_path):
    nul = tmp_path / "a\0b"
    assert bot.xdc_same_file(nul, tmp_path / "x") is False
    assert bot.xdc_same_file(nul, nul) is True


def test_the_full_line_says_what_the_file_holds_and_the_lines_own_size(tmp_path, row_write):
    out = tmp_path / "t.jsonl"
    out.write_bytes(b"x" * 10)
    one = _line_len(1001, 100, NOTES, None, "Tally")
    bot.xdc_row_write(_row(out, cap=one + 9), 1001, 100, NOTES)
    [line] = row_write
    assert f"is at its cap of {one + 9} bytes (it holds 10, this line is {one})" in line
    assert out.read_bytes() == b"x" * 10 and bot.XDC_ROW_FILE == {"full": 1, "failed": 0}


def test_a_line_exactly_the_caps_size_is_written_to_a_file_not_there(tmp_path, row_write):
    out = tmp_path / "d" / "t.jsonl"
    one = _line_len(1001, 100, NOTES, None, "Tally")
    bot.xdc_row_write(_row(out, cap=one), 1001, 100, NOTES)
    assert out.stat().st_size == one and bot.XDC_ROW_FILE == {"full": 0, "failed": 0}


@pytest.mark.parametrize("dangling", [False, True])
def test_a_symlinks_refusal_says_it_is_a_symlink(tmp_path, dangling):
    target = tmp_path / "target.jsonl"
    if not dangling:
        target.write_text("")
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    rows, refused = _load(_file_row(tmp_path, f'file = "{link}"', name="Bad"))
    assert list(rows) == ["Good"]
    [line] = refused
    assert "'Bad'" in line and line.endswith("is a symlink")


# --- one file: resolved, folded, normalized -------

def _dirs(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "linkdir"
    link.symlink_to(real)
    return real, link


def _two_rows(tmp_path, first, second):
    text = f'[app.First]\nfile = "{first}"\n\n[app.Second]\nfile = "{second}"\n'
    return _write(tmp_path / "apps.toml", text)


def _keeps_first(tmp_path, first, second, same):
    rows, refused = xdc_apps.load(_two_rows(tmp_path, first, second), bot.xdc_parse_match, same_file=same)
    assert list(rows) == ["First"]
    [line] = refused
    assert line.startswith("app 'Second' refused: ") and "app 'First'" in line


def test_folded_resolves_normalizes_and_casefolds(tmp_path):
    f = xdc_apps.folded
    assert f(tmp_path / "caf\u00e9.jsonl") == f(tmp_path / "cafe\u0301.jsonl")
    assert f(tmp_path / "stra\u00dfe.jsonl") == f(tmp_path / "STRASSE.jsonl")
    # one name by Unicode's own rule (alpha, ypogegrammeni, psili, and the one letter of the three):
    # they fold to one only when the name is decomposed BEFORE the casefold
    assert f(tmp_path / "\u03b1\u0345\u0313.jsonl") == f(tmp_path / "\u1f80.jsonl")
    assert f(tmp_path / "a.jsonl") != f(tmp_path / "b.jsonl")
    real, link = _dirs(tmp_path)
    assert f(link / "x.jsonl") == f(real / "x.jsonl")


def test_folded_falls_back_when_the_path_cannot_be_resolved(tmp_path, monkeypatch):
    for exc in (OSError, ValueError):
        def boom(p, exc=exc):
            raise exc("no")
        monkeypatch.setattr(xdc_apps.os.path, "realpath", boom)
        assert xdc_apps.folded(tmp_path / "Two.jsonl") == xdc_apps.folded(tmp_path / "tWO.jsonl")


@pytest.mark.parametrize("same", [bot.xdc_same_file, None])
def test_two_rows_by_the_sharp_s_pair_keep_the_first(tmp_path, same):
    _keeps_first(tmp_path, tmp_path / "stra\u00dfe.jsonl", tmp_path / "strasse.jsonl", same)


@pytest.mark.parametrize("same", [bot.xdc_same_file, None])
def test_two_rows_composed_and_decomposed_keep_the_first(tmp_path, same):
    _keeps_first(tmp_path, tmp_path / "caf\u00e9.jsonl", tmp_path / "cafe\u0301.jsonl", same)


@pytest.mark.parametrize("same", [bot.xdc_same_file, None])
def test_two_rows_through_a_symlinked_folder_in_another_case_keep_the_first(tmp_path, same):
    real, link = _dirs(tmp_path)
    _keeps_first(tmp_path, link / "Sym.jsonl", real / "sym.jsonl", same)


def test_a_row_reaching_a_reserved_file_through_a_symlinked_folder_is_refused(tmp_path):
    real, link = _dirs(tmp_path)
    xin = real / "Taps.jsonl"
    path = _file_row(tmp_path, f'file = "{link / "taps.jsonl"}"', name="Bad")
    rows, refused = xdc_apps.load(path, bot.xdc_parse_match, reserved=(("DC_XDC_IN", xin),),
                                  same_file=bot.xdc_same_file)
    assert list(rows) == ["Good"] and not xin.exists()
    [line] = refused
    assert "'Bad'" in line and "DC_XDC_IN's file" in line


def test_rows_that_are_two_files_both_load(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "other").mkdir()
    pairs = [(tmp_path / "a.jsonl", tmp_path / "b.jsonl"),
             (tmp_path / "real" / "x.jsonl", tmp_path / "other" / "x.jsonl"),
             (tmp_path / "cafe.jsonl", tmp_path / "caf\u00e9.jsonl")]
    for first, second in pairs:
        rows, refused = xdc_apps.load(_two_rows(tmp_path, first, second), bot.xdc_parse_match,
                                      same_file=bot.xdc_same_file)
        assert list(rows) == ["First", "Second"] and refused == []


# --- what the passes left: once a row, a bound on the reasons, the line's own size -------

@pytest.mark.parametrize("same", [bot.xdc_same_file, None])
def test_two_rows_whose_folders_differ_only_in_case_keep_the_first(tmp_path, same):
    _keeps_first(tmp_path, tmp_path / "REAL" / "x.jsonl", tmp_path / "real" / "x.jsonl", same)


def test_folded_decomposes_where_composing_would_tell_two_names_apart(tmp_path):
    import unicodedata

    a, b = "\u1fb7.jsonl", "\u0391\u0345\u0342.jsonl"
    assert xdc_apps.folded(tmp_path / a) == xdc_apps.folded(tmp_path / b)

    def nfc(n):
        return unicodedata.normalize("NFC", unicodedata.normalize("NFC", n).casefold())

    assert nfc(a) != nfc(b)
    _keeps_first(tmp_path, tmp_path / a, tmp_path / b, None)
    _keeps_first(tmp_path, tmp_path / a, tmp_path / b, bot.xdc_same_file)


def test_load_folds_each_path_once(tmp_path, monkeypatch):
    calls = []
    real = xdc_apps.folded

    def counting(p):
        calls.append(str(p))
        return real(p)

    monkeypatch.setattr(xdc_apps, "folded", counting)
    text = "".join(f'[app.A{i}]\nfile = "{tmp_path / f"f{i}.jsonl"}"\n\n' for i in range(12))
    path = _write(tmp_path / "apps.toml", text)
    reserved = (("DC_XDC_IN", tmp_path / "in.jsonl"), ("DC_XDC_RT_IN", tmp_path / "rt.jsonl"))
    rows, refused = xdc_apps.load(path, bot.xdc_parse_match, reserved=reserved, same_file=None)
    assert len(rows) == 12 and refused == []
    assert len(calls) == 15 and len(set(calls)) == 15


def test_one_file_takes_names_folded_already(monkeypatch):
    def boom(p):
        raise AssertionError("folded called")

    monkeypatch.setattr(xdc_apps, "folded", boom)
    assert xdc_apps.one_file(lambda a, b: False, "/a", "/b", "x", "x") is True
    assert xdc_apps.one_file(lambda a, b: False, "/a", "/b", "x", "y") is False
    seen = []
    monkeypatch.setattr(xdc_apps, "folded", lambda p: seen.append(p) or "x")
    assert xdc_apps.one_file(lambda a, b: False, "/a", "/b", "x") is True
    assert seen == ["/b"]


def _refusing(monkeypatch, reasons):
    def load(*a, **k):
        raise xdc_apps.Refused(reasons[0])

    monkeypatch.setattr(xdc_apps, "load", load)


def _look(reg, path, clock, step=None):
    clock.t += xdc_apps.STAT_EVERY_S + 0.1 if step is None else step
    n = os.stat(path).st_mtime_ns + 1_000_000_000
    os.utime(path, ns=(n, n))
    reg.rows()


def test_a_seventeenth_reason_waits_a_minute_and_the_oldest_goes(tmp_path, monkeypatch):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, logged = _registry(path, clock)
    reasons = [None]
    _refusing(monkeypatch, reasons)

    def said():
        return [ln for ln in logged if "REFUSED" in ln]

    for n in range(1, 17):
        reasons[0] = f"reason {n}"
        _look(reg, path, clock)
    assert len(said()) == 16
    for n in range(17, 21):
        reasons[0] = f"reason {n}"
        _look(reg, path, clock)
    assert len(said()) == 16 and len(reg._said) == 16 and "reason 17" not in reg._said
    reasons[0] = "reason 21"
    # half a second past a minute after the 16th LINE, 56 s after look 20: the looks that said nothing moved no time
    _look(reg, path, clock, step=xdc_apps.SAID_SLOW_S - 4 * (xdc_apps.STAT_EVERY_S + 0.1) + 0.5)
    assert len(said()) == 17 and "reason 21" in said()[-1]
    assert len(reg._said) == 16 and "reason 1" not in reg._said and "reason 21" in reg._said
    monkeypatch.undo()
    _write(path, GOOD)
    _look(reg, path, clock)
    assert reg._said == {} and reg._said_at is None and "Annotate" in reg.rows()


def test_a_reason_said_before_is_not_said_again_at_the_bound(tmp_path, monkeypatch):
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, logged = _registry(path, clock)
    reasons = [None]
    _refusing(monkeypatch, reasons)
    for n in range(1, 17):
        reasons[0] = f"reason {n}"
        _look(reg, path, clock)
    before = list(logged)
    _look(reg, path, clock, step=xdc_apps.SAID_SLOW_S)
    assert logged == before and len(reg._said) == 16 and "reason 1" in reg._said


def test_the_full_line_of_a_line_over_the_cap_by_itself_gives_its_own_size(tmp_path, row_write):
    out = tmp_path / "t.jsonl"
    out.write_text("0123456789")
    one = _line_len(1001, 100, NOTES, None, "Tally")
    bot.xdc_row_write(_row(out, cap=one - 1), 1001, 100, NOTES)
    [line] = row_write
    assert line == (f"XDC APP Tally: a line of {one} bytes is over {out}'s cap of {one - 1} bytes "
                    f"by itself; msg 1001 serial 100 dropped (1 this run; said once a minute)")
    assert out.read_text() == "0123456789" and "it holds" not in line


# --- what the pass of a9eb2df left: the minute is a minute, from the last reason said, the file left alone -------

def _sixteen(tmp_path, monkeypatch):
    """A registry at the bound: sixteen reasons said, 1.1 s apart. -> clock, path, reg, reasons, said()."""
    clock = Clock()
    path = _write(tmp_path / "apps.toml", GOOD)
    reg, logged = _registry(path, clock)
    reasons = [None]
    _refusing(monkeypatch, reasons)
    for n in range(1, 17):
        reasons[0] = f"reason {n}"
        _look(reg, path, clock)
    assert len(logged) == 16 and reg._said_at == clock.t        # no good load yet: the sixteen lines
    return clock, path, reg, reasons, lambda: [ln for ln in logged if "REFUSED" in ln]


def test_the_file_left_alone_says_its_seventeenth_reason_when_the_minute_is_up(tmp_path, monkeypatch):
    """His R1 and L15. The seventeenth mistake is saved once and the file is then left alone. A refused load
    forgets the file's stamp, so every look loads it again: silent at each look inside the minute, the last
    of them under a second before it is up, and said at the first look after."""
    clock, path, reg, reasons, said = _sixteen(tmp_path, monkeypatch)
    at16 = clock.t
    stamp = os.stat(path).st_mtime_ns
    reasons[0] = "reason 17"
    looks = 0
    while clock.t + xdc_apps.STAT_EVERY_S + 0.1 < at16 + xdc_apps.SAID_SLOW_S:
        clock.t += xdc_apps.STAT_EVERY_S + 0.1
        reg.rows()
        looks += 1
        assert len(said()) == 16 and "reason 17" not in reg._said, clock.t - at16
    assert looks > 50 and at16 + xdc_apps.SAID_SLOW_S - clock.t < 1.0
    clock.t = at16 + xdc_apps.SAID_SLOW_S + 0.5
    reg.rows()
    assert len(said()) == 17 and "reason 17" in said()[-1]
    assert len(reg._said) == 16 and "reason 1" not in reg._said
    assert os.stat(path).st_mtime_ns == stamp            # nobody touched the file


def test_the_minute_counts_from_the_last_reason_said(tmp_path, monkeypatch):
    """His L22. The seventeenth reason is said a minute after the sixteenth line; an eighteenth a second
    after that is silent, and is said a minute after the seventeenth LINE, the oldest going again."""
    clock, path, reg, reasons, said = _sixteen(tmp_path, monkeypatch)
    reasons[0] = "reason 17"
    _look(reg, path, clock, step=xdc_apps.SAID_SLOW_S + 0.5)
    assert len(said()) == 17 and "reason 17" in said()[-1]
    at17 = clock.t
    reasons[0] = "reason 18"
    _look(reg, path, clock)
    assert len(said()) == 17 and "reason 18" not in reg._said
    _look(reg, path, clock, step=xdc_apps.SAID_SLOW_S - (xdc_apps.STAT_EVERY_S + 0.1) - 0.5)
    assert clock.t == pytest.approx(at17 + xdc_apps.SAID_SLOW_S - 0.5)
    assert len(said()) == 17 and "reason 18" not in reg._said     # half a second short of the minute
    _look(reg, path, clock, step=1.0)
    assert len(said()) == 18 and "reason 18" in said()[-1]
    assert len(reg._said) == 16 and "reason 2" not in reg._said and "reason 3" in reg._said
