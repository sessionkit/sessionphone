"""The bot's status starts with "Agent on VoiceMode", so the VoiceMode app
shows the contact as an agent.

Fakes only: no account, rpc-server, relay, launchd job or dc.db.
"""
import pytest

from sessionphone import settings
from sessionphone.bridge import bot

MARK = "Agent on VoiceMode"

SAYS_AGENT = [MARK, "agent on voicemode", "  " + MARK, MARK + ": Tess", MARK + "\nTess"]


class FakeAccount:
    """Core's config as a dict, every write recorded in order with start_io."""

    def __init__(self, config=None, refuse_get=None, refuse_set=None):
        self.config = dict(config or {})
        self.calls = []
        self.refuse_get = refuse_get
        self.refuse_set = refuse_set

    def get_config(self, key):
        if self.refuse_get:
            raise self.refuse_get
        return self.config.get(key)

    def set_config(self, key, value):
        if self.refuse_set:
            raise self.refuse_set
        self.calls.append(("set_config", key, value))
        self.config[key] = value

    # what main() needs of an account up to its "online as" line
    def is_configured(self):
        return True

    def list_transports(self):
        return [{"addr": "ada1x2y3z@relay.example.org"}]

    def start_io(self):
        self.calls.append(("start_io",))


@pytest.fixture
def logged(monkeypatch):
    lines = []
    monkeypatch.setattr(bot, "log", lines.append)
    return lines


def test_the_mark_is_the_apps_words():
    assert bot.AGENT_MARK == MARK


@pytest.mark.parametrize("status", SAYS_AGENT)
def test_says_agent(status):
    assert bot.says_agent(status) is True


@pytest.mark.parametrize("status", [None, "", MARK + "X", MARK + "2", "An " + MARK, "Tess"])
def test_does_not_say_agent(status):
    assert bot.says_agent(status) is False


@pytest.mark.parametrize("config", [{}, {"selfstatus": None}, {"selfstatus": ""},
                                    {"selfstatus": " \n\t "}])
def test_no_status_gets_the_mark_alone(logged, config):
    acct = FakeAccount(config)
    assert bot.agent_mark(acct) is True
    assert acct.calls == [("set_config", "selfstatus", MARK)]
    assert len(logged) == 1 and logged[0].startswith("agent mark:") and MARK in logged[0], logged


@pytest.mark.parametrize("own, want", [
    ("  Luke's assistant \n", MARK + "\nLuke's assistant"),
    (MARK + "X", MARK + "\n" + MARK + "X"),
    ("first\nsecond", MARK + "\nfirst\nsecond"),
])
def test_the_owners_line_is_kept_under_the_words(logged, own, want):
    acct = FakeAccount({"selfstatus": own})
    assert bot.agent_mark(acct) is True
    assert acct.calls == [("set_config", "selfstatus", want)]
    assert len(logged) == 1 and logged[0].startswith("agent mark:") and MARK in logged[0], logged
    assert "assistant" not in logged[0] and "second" not in logged[0], logged


@pytest.mark.parametrize("status", SAYS_AGENT)
def test_a_status_that_says_agent_is_left_alone(logged, status):
    acct = FakeAccount({"selfstatus": status})
    assert bot.agent_mark(acct) is False
    assert acct.calls == [] and logged == []


@pytest.mark.parametrize("which", ["refuse_get", "refuse_set"])
def test_a_config_call_that_raises_never_stops_the_bot(logged, which):
    acct = FakeAccount({}, **{which: RuntimeError("rpc gone")})
    assert bot.agent_mark(acct) is False
    assert len(logged) == 1, logged
    assert logged[0].startswith("WARNING: agent mark:"), logged
    assert "RuntimeError" in logged[0] and "rpc gone" in logged[0], logged


@pytest.mark.parametrize("config", [{"bot": "1"}, {}])
def test_the_bot_flag_is_never_touched(logged, config):
    acct = FakeAccount(config)
    bot.agent_mark(acct)
    assert [c[1] for c in acct.calls] == ["selfstatus"]
    assert acct.config.get("bot") == config.get("bot")


# ---- main(): the mark is set before IO -----------------------------------------

class Online(Exception):
    """Raised by the log stand-in at the "online as" line: main() stops there."""


class FakeRpc:
    def __init__(self, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _run_main(monkeypatch, tmp_path, account):
    """bot.main() up to "online as", everything before the account stubbed, on
    a home, root and settings file of the test's own."""
    def log(msg):
        if msg.startswith("online as"):
            raise Online(msg)
    for name in ("HOME", "TMPDIR"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(settings, "FILE", str(tmp_path / "phone.json"))
    monkeypatch.setattr(bot.dc_env, "ROOT", tmp_path / "root")
    monkeypatch.setattr(bot, "PID_FILE", tmp_path / "root" / "bot.pid")
    monkeypatch.setattr(bot.dc_env, "home_dir", lambda: tmp_path / "root")
    for name in ("check_root", "check_stt", "check_profile_files", "take_home_lock",
                 "check_stale_outbox", "relink", "clear_stale_live", "stop_on_sigterm"):
        monkeypatch.setattr(bot, name, lambda: None)
    monkeypatch.setattr(bot.pidfile, "write", lambda *a: False)
    monkeypatch.setattr(bot, "POLICY", None)
    monkeypatch.setattr(bot, "POLICY_HOME", None)
    monkeypatch.setattr(bot, "log", log)
    monkeypatch.setattr(bot.seatmail, "check", lambda *a, **k: None)
    monkeypatch.setattr(bot.seatmail, "setup", lambda *a, **k: "stub")
    monkeypatch.setattr(bot.seatmail, "seat", lambda *a, **k: "stub")
    monkeypatch.setattr(bot.seatmail, "signing", lambda *a, **k: ("stub", "stub"))
    monkeypatch.setattr(bot.seatmail, "id_host", lambda *a, **k: "stub")
    monkeypatch.setattr(bot.seatmail, "carrier", lambda *a, **k: "stub")
    monkeypatch.setattr(bot.seat, "have_box", lambda env, shell: bot.seat.Box("stub", "stub@h", "/box"))
    monkeypatch.setattr(bot.seat, "hear_words", lambda *a: "stub")
    monkeypatch.setattr(bot.dc_env, "take_mail_host", lambda: "test")
    monkeypatch.setattr(bot.dc_env, "HOST_PROBLEM", None)
    monkeypatch.setattr(bot.dc_env, "callers_problem", lambda *a, **k: None)
    monkeypatch.setattr(bot.dc_env, "callers_ignored", lambda *a, **k: None)
    monkeypatch.setattr(bot.dc_env, "AGENT", "ada")
    monkeypatch.setattr(bot, "PROFILE", "")
    monkeypatch.setattr(bot, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(bot.SPOOL, "counts", lambda: (0, 0))
    monkeypatch.setattr(bot, "server_choice", lambda: ("/venv/bin/deltachat-rpc-server", "venv", "test"))
    monkeypatch.setattr(bot, "Rpc", FakeRpc)
    monkeypatch.setattr(bot, "DeltaChat",
                        lambda rpc: type("DC", (), {"get_all_accounts": lambda s: [account]})())
    with pytest.raises(Online):
        bot.main()


def test_main_sets_the_mark_before_io(monkeypatch, tmp_path):
    acct = FakeAccount({})
    _run_main(monkeypatch, tmp_path, acct)
    mark = ("set_config", "selfstatus", MARK)
    assert mark in acct.calls and ("start_io",) in acct.calls, acct.calls
    assert acct.calls.index(mark) < acct.calls.index(("start_io",)), acct.calls
