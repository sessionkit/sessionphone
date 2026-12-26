"""setup and link say so on stderr when they turn the account's bot flag off."""
from __future__ import annotations

import ast
import pathlib
import re

import pytest
from click.testing import CliRunner

from sessionphone import account, cli
from sessionphone.bridge import dc_env, demoroad

ROOT = pathlib.Path(__file__).resolve().parent.parent
HEAD = "NOTICE: turned the account's bot flag OFF"
BOT_LAST = "Chat apps no longer show this account as a bot."


def said_on(profile):
    """(the notice this root says, the one it must not say)."""
    both = (account.FLAG_OFF_NOTICE_DEMO, account.FLAG_OFF_NOTICE)
    return both if profile == "demo" else both[::-1]


def the_bots_line():
    """The whole string bot.py's bot_flag_off logs when it turned the flag off:
    read from the source, never by importing the bot."""
    tree = ast.parse((ROOT / "src/sessionphone/bridge/bot.py").read_text())
    (fn,) = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "bot_flag_off"]
    said = [c.args[0].value for c in ast.walk(fn)
            if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "log" and c.args
            and isinstance(c.args[0], ast.Constant) and str(c.args[0].value).startswith(HEAD)]
    (line,) = said
    return line


class Online(Exception):
    """start_io() was reached."""


class Acct:
    """HOW: core "keeps", "drops" or "raises" on bot=0. RAISE_FIRST_GET: the
    first get_config raises."""

    def __init__(self, bot="1", how="keeps", raise_first_get=False):
        self.config, self.how = {"bot": bot}, how
        self.raise_first_get, self.gets = raise_first_get, 0

    def is_configured(self):
        return True

    def init_transports(self, *qr):
        pass

    def get_config(self, key):
        self.gets += 1
        if self.raise_first_get and self.gets == 1:
            raise RuntimeError("read failed")
        return self.config.get(key)

    def set_config(self, key, value):
        if key == "bot" and self.how == "raises":
            raise RuntimeError("core said no")
        if key != "bot" or self.how == "keeps":
            self.config[key] = value

    def start_io(self):
        raise Online


@pytest.fixture
def on(tmp_path, monkeypatch):
    monkeypatch.setenv("SESSIONPHONE_ROOT", str(tmp_path / "phone"))
    monkeypatch.delenv(f"{dc_env.ALIAS}PROFILE", raising=False)

    def on(profile, acct):
        if profile:
            monkeypatch.setenv("DC_PROFILE", profile)
        else:
            monkeypatch.delenv("DC_PROFILE", raising=False)
        monkeypatch.setattr(account, "_open", lambda create=False: iter([acct]))
        monkeypatch.setattr(demoroad, "first", lambda acc: None)     # the demo's gate: test_setup_link_flag.py
        return acct
    return on


VERBS = {
    "setup": lambda: account.setup("Demo"),
    "link-short": lambda: account.link(timeout=1, greet=False),
    "link": lambda: account.link(),
}
profiles = pytest.mark.parametrize("profile", ["demo", "", "work"])
verbs = pytest.mark.parametrize("verb", VERBS)


@profiles
@verbs
def test_found_on_it_says_the_notice_once_on_stderr(profile, on, verb, capsys):
    on(profile, Acct("1"))
    with pytest.raises(Online):
        VERBS[verb]()
    out, err = capsys.readouterr()
    want, never = said_on(profile)
    assert err.count(want) == 1 and err.count(HEAD) == 1
    assert never not in err
    assert HEAD not in out


@profiles
@verbs
@pytest.mark.parametrize("before", ["0", None])
def test_found_off_or_unset_it_says_nothing(profile, on, verb, before, capsys):
    on(profile, Acct(before))
    with pytest.raises(Online):
        VERBS[verb]()
    out, err = capsys.readouterr()
    assert "NOTICE" not in err and "NOTICE" not in out


@profiles
@verbs
@pytest.mark.parametrize("how", ["drops", "raises"])
def test_a_flag_that_will_not_go_off_says_no_notice(profile, on, verb, how, capsys):
    on(profile, Acct("1", how))
    with pytest.raises(account.FlagOn):
        VERBS[verb]()
    out, err = capsys.readouterr()
    assert "NOTICE" not in err and "NOTICE" not in out


@profiles
@pytest.mark.parametrize("before,want", [("1", True), ("0", False), (None, False)])
def test_flag_off_first_returns_whether_it_turned_it_off(profile, on, before, want):
    a = on(profile, Acct(before))
    assert account.flag_off_first(a) is want


@profiles
@verbs
def test_a_read_that_raises_says_nothing_and_still_turns_it_off(profile, on, verb, capsys):
    a = on(profile, Acct("1", raise_first_get=True))
    with pytest.raises(Online):
        VERBS[verb]()
    out, err = capsys.readouterr()
    assert "NOTICE" not in err and "NOTICE" not in out
    assert a.config["bot"] == "0"


@profiles
@pytest.mark.parametrize("argv", [["link", "--timeout", "1", "--no-greet"],
                                  ["setup", "--name", "Demo"]])
def test_the_cli_says_it_on_stderr(profile, on, argv):
    on(profile, Acct("1"))
    r = CliRunner().invoke(cli.main, argv)
    want, never = said_on(profile)
    assert r.stderr.count(want) == 1 and r.stderr.count(HEAD) == 1
    assert never not in r.stderr
    assert HEAD not in r.stdout


def test_the_notice_starts_as_the_bots_line():
    assert account.FLAG_OFF_NOTICE.startswith(HEAD)
    assert account.FLAG_OFF_NOTICE_DEMO.startswith(HEAD)
    assert the_bots_line().startswith(HEAD)


def test_off_the_demo_what_follows_the_head_is_the_bots_word_for_word():
    """Two copies of three sentences: a change to one alone fails here."""
    bots = the_bots_line()
    assert bots.startswith(HEAD + " (it was on, set by an older setup). ")
    assert account.FLAG_OFF_NOTICE.startswith(HEAD + " (it was on). ")
    assert account.FLAG_OFF_NOTICE.split("). ", 1)[1] == bots.split("). ", 1)[1]
    assert bots.endswith(BOT_LAST)


def test_each_roots_notice_is_as_written():
    assert account.FLAG_OFF_NOTICE == (
        "NOTICE: turned the account's bot flag OFF (it was on). A stranger's first message is now "
        "held as a contact request, flagged, instead of reaching the agent as an ordinary message. "
        "Strangers and groups this account already accepted stay accepted. "
        "Chat apps no longer show this account as a bot.")
    assert account.FLAG_OFF_NOTICE_DEMO == (
        "NOTICE: turned the account's bot flag OFF (it was on). A chat is accepted here by the demo "
        "itself, 1:1 only; with the flag on, core accepted every contact request by itself, a group's "
        "too. Chat apps no longer show this account as a bot.")


def test_the_demos_notice_names_no_agent_and_no_held_request():
    """The demo's root has no agent, and the demo accepts a stranger's 1:1 chat itself."""
    demo = account.FLAG_OFF_NOTICE_DEMO
    assert "agent" not in demo and "held" not in demo and "stay accepted" not in demo
    assert "1:1 only" in demo and "demo" in demo
    assert "demo" not in account.FLAG_OFF_NOTICE


def test_the_readme_says_setup_and_link_say_it():
    text = (ROOT / "README.md").read_text()
    start = "**An account an older setup made turns the setting off on its first start.**"
    para = text[text.index(start):].split("\n\n")[0].replace("\n", " ")
    para = re.sub(r"\s+", " ", para)
    for need in ("sessionphone setup", "sessionphone link", "stderr", HEAD):
        assert need in para
