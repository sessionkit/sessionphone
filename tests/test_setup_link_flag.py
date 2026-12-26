"""On every root, whatever DC_PROFILE says, `setup` and `link` turn the
account's bot flag off before it goes online, and do not go online when
they cannot.

The demo's start turns the flag on to list every contact, and off again
before its own start_io(); an older setup left it on. A start refused
before its wipe, or killed between the wipe and settle, leaves it on, and
with it on core accepts every contact request by itself, a group's too
(bridge/demo.py, flag_off). So a root of any profile is made safe the same
way, or the verb refuses: FlagOn, the reason said, exit 1, nothing online."""
from __future__ import annotations

import pytest

from sessionphone import account
from sessionphone.bridge import dc_env, demoroad

ADDRESS = "bot@relay.example"


class Online(Exception):
    """start_io() was reached: the account went online."""


class Acct:
    """What setup() and link() use before they go online; every call is
    recorded, in order. HOW: how core takes bot=0 ("keeps", "drops" it, or
    "raises"). CONFIGURED: False is an account setup has yet to make, where
    core goes online by itself inside init_transports. QR: what
    init_transports was given, () for the relay that answers fastest."""

    def __init__(self, bot="1", how="keeps", configured=True):
        self.config, self.how, self.calls = {"bot": bot}, how, []
        self.configured, self.qr = configured, None

    def is_configured(self):
        return self.configured

    def init_transports(self, *qr):
        self.calls.append(("init_transports",))
        self.configured, self.qr = True, qr

    def get_config(self, key):
        self.calls.append(("get", key))
        return self.config.get(key)

    def set_config(self, key, value):
        self.calls.append(("set", key, value))
        if key == "bot" and self.how == "raises":
            raise RuntimeError(f"core said no ({ADDRESS})")
        if key != "bot" or self.how == "keeps":
            self.config[key] = value

    def start_io(self):
        self.calls.append(("start_io",))
        raise Online


@pytest.fixture
def on(tmp_path, monkeypatch):
    """-> on(profile, acct): ACCT is the account the verbs open, under PROFILE."""
    monkeypatch.setenv("SESSIONPHONE_ROOT", str(tmp_path / "phone"))
    monkeypatch.delenv(f"{dc_env.ALIAS}PROFILE", raising=False)

    def on(profile, acct):
        if profile:
            monkeypatch.setenv("DC_PROFILE", profile)
        else:
            monkeypatch.delenv("DC_PROFILE", raising=False)
        monkeypatch.setattr(account, "_open", lambda create=False: iter([acct]))
        monkeypatch.setattr(demoroad, "first", lambda acc: acc.calls.append(("road",)))
        return acct
    return on


PROFILES = ["demo", "", "work", "Demo", "demo2"]
pytestmark = pytest.mark.parametrize("profile", PROFILES)

RELAY = "DCACCOUNT:https://relay.example/new"
QRS = [None, RELAY]     # setup's two ways to make an account: any relay, or the QR's

VERBS = {
    "setup": lambda: account.setup("Demo"),
    "link": lambda: account.link(timeout=1, greet=False),
    "link-bare": lambda: account.link(),
    "link-forever": lambda: account.link(timeout=None),      # the CLI's --timeout 0
}


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("before", ["1", "0", None])
def test_on_every_root_the_flag_goes_off_before_the_account_goes_online(profile, on, verb, before):
    a = on(profile, Acct(bot=before))
    with pytest.raises(Online):
        VERBS[verb]()
    assert a.config["bot"] == "0"
    assert ("set", "bot", "0") in a.calls
    assert a.calls.index(("set", "bot", "0")) < a.calls.index(("start_io",)), "off BEFORE start_io"
    assert a.calls[-1] == ("start_io",)


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize("how, said", [("raises", "RuntimeError"), ("drops", "core did not keep bot=0")])
def test_on_every_root_a_flag_that_will_not_go_off_keeps_the_account_offline(profile, on, verb, how, said):
    a = on(profile, Acct(bot="1", how=how))
    with pytest.raises(account.FlagOn) as got:
        VERBS[verb]()
    assert ("start_io",) not in a.calls, "never online with the flag on"
    assert f"bot flag may still be on ({said})" in str(got.value)
    assert str(got.value) == (f"the account's bot flag may still be on ({said}), and with it on core "
                              "accepts every contact request by itself: not going online")
    assert ADDRESS not in str(got.value), "the error is said by its kind, never its text"
    assert a.config["bot"] == "1"


@pytest.mark.parametrize("qr", QRS)
@pytest.mark.parametrize("before", ["1", "0", None])
def test_on_every_root_setup_turns_the_flag_off_before_it_makes_the_account(profile, on, before, qr):
    a = on(profile, Acct(bot=before, configured=False))
    if profile == "demo" and qr is None:        # its gate knows one relay (road_first)
        with pytest.raises(demoroad.NoRoad, match="DCACCOUNT: QR"):
            account.setup("Demo")
        assert ("init_transports",) not in a.calls and ("start_io",) not in a.calls
        return
    with pytest.raises(Online):
        account.setup("Demo", relay_qr=qr)
    assert a.qr == ((qr,) if qr else ()), "the QR, when there is one, is what core is given"
    assert a.config["bot"] == "0"
    made = a.calls.index(("init_transports",))
    assert a.calls.index(("set", "bot", "0")) < made, "off BEFORE core goes online by itself"
    assert not [c for c in a.calls[made:] if c[:2] == ("set", "bot")], "and nothing turns it on after"
    assert a.calls[-1] == ("start_io",)


@pytest.mark.parametrize("qr", QRS)
@pytest.mark.parametrize("how", ["raises", "drops"])
def test_on_every_root_setup_makes_no_account_while_the_flag_will_not_go_off(profile, on, how, qr):
    a = on(profile, Acct(bot="1", how=how, configured=False))
    with pytest.raises(account.FlagOn):
        account.setup("Demo", relay_qr=qr)
    assert ("init_transports",) not in a.calls, "core never goes online by itself with the flag on"
    assert ("start_io",) not in a.calls and not a.configured


@pytest.mark.parametrize("args", [["link", "--timeout", "1", "--no-greet"], ["link"], ["link", "--timeout", "0"]],
                         ids=["timeout-no-greet", "bare", "forever"])
def test_the_cli_says_why_and_exits_1_when_the_flag_will_not_go_off(profile, on, args):
    from click.testing import CliRunner

    from sessionphone.cli import main
    a = on(profile, Acct(bot="1", how="drops"))
    r = CliRunner().invoke(main, args)
    assert r.exit_code == 1, r.output
    assert "bot flag may still be on (core did not keep bot=0)" in r.output
    assert "Traceback" not in r.output and ("start_io",) not in a.calls


@pytest.mark.parametrize("configured", [True, False])
def test_the_clis_setup_says_why_and_exits_1_when_the_flag_will_not_go_off(profile, on, configured):
    from click.testing import CliRunner

    from sessionphone.cli import main
    a = on(profile, Acct(bot="1", how="drops", configured=configured))
    r = CliRunner().invoke(main, ["setup", "--name", "Demo"])
    assert r.exit_code == 1, r.output
    assert "bot flag may still be on (core did not keep bot=0)" in r.output
    assert "Traceback" not in r.output and "INVITE" not in r.output
    assert ("start_io",) not in a.calls and ("init_transports",) not in a.calls


# ---- the demo's gate

@pytest.mark.parametrize("verb", VERBS)
def test_the_demo_alone_is_put_on_its_gate_before_it_goes_online(profile, on, verb):
    a = on(profile, Acct())
    with pytest.raises(Online):
        VERBS[verb]()
    assert a.calls.count(("road",)) == (profile == "demo")
    assert profile != "demo" or a.calls.index(("road",)) < a.calls.index(("start_io",))


def test_the_demo_is_put_on_its_gate_before_its_account_is_made(profile, on):
    a = on(profile, Acct(configured=False))
    with pytest.raises(Online):
        account.setup("Demo", relay_qr=RELAY)
    assert profile != "demo" or a.calls.index(("road",)) < a.calls.index(("init_transports",))


def test_a_demo_with_no_gate_makes_no_account_and_the_cli_says_why(profile, on, monkeypatch):
    from click.testing import CliRunner

    from sessionphone.cli import main

    def none(acc):
        raise demoroad.NoRoad("no gate answers")
    a = on(profile, Acct(configured=False))
    monkeypatch.setattr(demoroad, "first", none)
    r = CliRunner().invoke(main, ["setup", "--name", "Demo", "--relay", RELAY])
    assert (("init_transports",) in a.calls) == (profile != "demo")
    if profile == "demo":
        assert r.exit_code == 1 and "no gate answers" in r.output and "Traceback" not in r.output
