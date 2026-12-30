"""Who may ring the bot: an allowlist on every profile, failing closed, each
approved caller bound to a key fingerprint."""
import asyncio
import pathlib
import types

import _keyfakes as kf
import pytest

from sessionphone import account, channels, keygate
from sessionphone.bridge import calls

BOB = "bob@example.org"


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    monkeypatch.setattr(calls, "CALLERS_FILE", tmp_path / "callers.txt")
    monkeypatch.setattr(calls, "PROFILE", "")
    monkeypatch.delenv("DC_CALLERS", raising=False)
    monkeypatch.delenv("PIP_CHAT_CALLERS", raising=False)
    started, logged = [], []
    monkeypatch.setattr(calls, "log", logged.append)
    monkeypatch.setattr(calls, "CallSession", lambda *a, **k: started.append(a) or types.SimpleNamespace(run=None))
    monkeypatch.setattr(calls.asyncio, "run_coroutine_threadsafe", lambda coro, loop: coro.close())
    b = types.SimpleNamespace(sessions={}, loop=None)
    b.incoming = types.MethodType(calls.CallManager.incoming, b)
    return b, started, logged, tmp_path


def event(chat=12, msg=7):
    return types.SimpleNamespace(msg_id=msg, chat_id=chat, place_call_info="sdp", has_video=False)


def ring(b, contact, msg=7):
    """A call from CONTACT, through CallManager.incoming."""
    b.incoming(kf.Account([contact], calls={msg: contact}), event(msg=msg))


def pinned(tmp, addr=BOB, fpr=kf.FPR_K1, note="Bob"):
    (tmp / "callers.txt").write_text(f"{keygate.MARKER}\n# the owner\n{addr}  key:{fpr}  # {note}\n")


def test_no_list_means_nobody_rings(bridge):
    b, started, logged, _ = bridge
    ring(b, kf.Contact(10, BOB, kf.K1))
    assert not started and "REFUSED" in logged[-1] and "0 approved" in logged[-1]


@pytest.mark.parametrize("var", ["DC_CALLERS", "PIP_CHAT_CALLERS"])
def test_a_caller_only_in_the_env_is_refused(bridge, monkeypatch, var):
    """PHONE-132 design-001 (f): an env var never grants the right to ring."""
    b, started, logged, _ = bridge
    monkeypatch.setenv(var, "Bob@Example.org, other@x.org")
    ring(b, kf.Contact(10, BOB, kf.K1))
    assert not started and "REFUSED" in logged[-1] and "0 approved" in logged[-1]
    assert "DC_CALLERS" not in logged[-1]                  # the help names the file only


def test_the_listed_address_holding_the_listed_key_rings(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(10, "BOB@example.org", kf.K1))
    assert started


def test_the_listed_address_holding_another_key_is_refused(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(11, BOB, kf.K2))
    assert not started
    assert "REFUSED" in logged[-1] and BOB in logged[-1] and "not the listed one" in logged[-1]


def test_the_listed_key_at_another_address_rings_and_says_so(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(10, "bob@new.example.org", kf.K1))
    assert started and any("now writes bob@new.example.org" in line for line in logged)


def test_an_unpinned_line_is_refused_and_names_the_pin(bridge):
    b, started, logged, tmp = bridge
    (tmp / "callers.txt").write_text(f"{keygate.MARKER}\n{BOB}  # Bob\n")
    ring(b, kf.Contact(10, BOB, kf.K1))
    assert not started and "callers pin bob@example.org" in logged[-1]


def test_an_address_contact_is_refused(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    contact = kf.Contact(10, BOB, kf.K1, key_contact=False)
    ring(b, contact)
    assert not started and "REFUSED" in logged[-1] and contact.vcards == 0


def test_a_vcard_with_no_key_is_refused(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(10, BOB, kf.K1, card=kf.vcard(BOB, None)))
    assert not started and "REFUSED" in logged[-1]


def test_a_vcard_error_is_refused(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(10, BOB, kf.K1, vcard_error=RuntimeError("rpc down")))
    assert not started and "REFUSED" in logged[-1]


def test_a_stranger_is_refused_even_with_a_list(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    ring(b, kf.Contact(12, "stranger@nine.testrun.org", kf.V6))
    assert not started and "stranger@nine.testrun.org" in logged[-1]


def test_an_unreadable_caller_is_refused(bridge):
    b, started, logged, tmp = bridge
    pinned(tmp)
    b.incoming(kf.Account([], fail=True), event())
    assert not started and any("REFUSED" in line for line in logged)


def test_on_a_profile_the_contact_request_check_still_runs_after_the_key(bridge, monkeypatch):
    b, started, logged, tmp = bridge
    pinned(tmp)
    monkeypatch.setattr(calls, "PROFILE", "public")
    contact = kf.Contact(10, BOB, kf.K1)
    acc = kf.Account([contact], calls={7: contact})
    acc.get_chat_by_id = lambda cid: types.SimpleNamespace(
        get_basic_snapshot=lambda: types.SimpleNamespace(is_contact_request=True))
    b.incoming(acc, event())
    assert not started and "contact request" in logged[-1]


# ---- the upgrade: a callers file from an older version ----------------------


OWNER = "owner@example.org"
OLD_FILE = f"{OWNER}  # owner, joined 2030-06-09T00:00:00+0000\n"     # what link wrote before


def test_the_owner_still_rings_after_the_upgrade(bridge):
    """An owner line from before keys (address only, as `link` wrote it) is
    pinned at the bot's first start to the owner's one key contact, and the
    owner's call is answered; a contact with the owner's address and another
    key is not."""
    b, started, logged, tmp = bridge
    f = tmp / "callers.txt"
    f.write_text(OLD_FILE)
    f.chmod(0o600)
    owner = kf.Contact(10, OWNER, kf.K1)
    keygate.migrate(kf.Account([owner]), f, logged.append)        # the bot's start hook
    ring(b, owner)
    assert started, logged
    started.clear()
    ring(b, kf.Contact(11, OWNER, kf.K2), msg=8)
    assert not started and "not the listed one" in logged[-1]


def test_two_keys_on_the_owner_address_at_the_upgrade_ring_neither(bridge):
    b, started, logged, tmp = bridge
    f = tmp / "callers.txt"
    f.write_text(OLD_FILE)
    f.chmod(0o600)
    a, c = kf.Contact(10, OWNER, kf.K1), kf.Contact(11, OWNER, kf.K2)
    keygate.migrate(kf.Account([a, c]), f, logged.append)
    for n, who in enumerate((a, c)):
        ring(b, who, msg=20 + n)
        assert not started and "callers pin owner@example.org" in logged[-1]


ME = kf.Contact(1, "me@example.org", kf.K1)


def _in_chat(*people, fail=False):
    def chat(_id):
        if fail:
            raise RuntimeError("rpc down")
        return types.SimpleNamespace(get_contacts=lambda: list(people))
    return types.SimpleNamespace(get_chat_by_id=chat)


@pytest.mark.parametrize("people, note, fpr, owner", [
    ([ME, kf.Contact(10, BOB, kf.K1)], "owner, joined 2026-12-28", kf.FPR_K1, True),
    ([kf.Contact(10, "moved@example.org", kf.K1)], "Owner", kf.FPR_K1, True),      # the key decides, not the address
    ([kf.Contact(10, BOB, kf.K1)], "Bob", kf.FPR_K1, False),                       # let in, and not the owner
    ([kf.Contact(10, BOB, kf.K1)], "the owner's brother", kf.FPR_K1, False),
    ([kf.Contact(10, BOB, kf.K1)], "Owner's wife", kf.FPR_K1, False),
    ([kf.Contact(10, BOB, kf.K2)], "owner", kf.FPR_K1, False),                     # his address, another key
    ([kf.Contact(10, BOB)], "owner", kf.FPR_K1, False),                            # no key at all
    ([kf.Contact(10, BOB, kf.K1), kf.Contact(11, "eve@example.org", kf.K2)], "owner", kf.FPR_K1, False),
    ([ME], "owner", kf.FPR_K1, False),                                             # nobody else in it
])
def test_the_owner_is_known_by_the_key_whoever_rang(tmp_path, people, note, fpr, owner):
    pinned(tmp_path, fpr=fpr, note=note)
    assert keygate.is_owner(_in_chat(*people), 12, tmp_path / "callers.txt", print) is owner


def test_an_owner_who_cannot_be_read_is_not_the_owner(tmp_path):
    logged = []
    path = tmp_path / "callers.txt"
    assert keygate.is_owner(_in_chat(kf.Contact(10, BOB, kf.K1)), 12, path, logged.append) is False     # no list
    pinned(tmp_path, note="owner")
    assert keygate.is_owner(_in_chat(fail=True), 12, path, logged.append) is False
    assert keygate.is_owner(_in_chat(kf.Contact(10, BOB, kf.K1, vcard_error=RuntimeError("x"))), 12, path, logged.append) is False
    assert len(logged) == 2 and all("\n" not in line for line in logged)


@pytest.mark.parametrize("note", ["owner", "Bob"])
def test_a_call_learns_at_its_start_whether_the_owner_is_on_it(tmp_path, monkeypatch, note):
    pinned(tmp_path, note=note)
    monkeypatch.setattr(calls, "CALLERS_FILE", tmp_path / "callers.txt")
    monkeypatch.setattr(calls, "log", lambda *_a: None)
    s = types.SimpleNamespace(account=_in_chat(kf.Contact(10, BOB, kf.K1)), chat_id=12, msg_id=None, _listed=lambda: None)
    asyncio.run(calls.CallSession._names(s))
    assert s.owner_call is (note == "owner")


@pytest.mark.parametrize("note, owner", [
    ("owner", True), ("Owner, Bea, joined 2030-06-09", True), ("owner: Bea", True), ("owner (both phones)", True),
    ("Owner's wife", False), ("owner\u2019s wife", False), ("owners club", False), ("owner-in-law", False), ("owner2", False),
    ("the owner", False), ("Bea", False), ("", False),
])
def test_an_owners_note_begins_with_that_word_alone(tmp_path, note, owner):
    """Everywhere the same: the call's words, the alerts, the pin at the start and the bot's owner."""
    assert keygate.is_owner_note(note) is owner
    pinned(tmp_path, note=note)
    assert account.read_owner(tmp_path / "callers.txt") == (BOB if owner else None)
    assert channels.is_owner(channels.Entry("bea", BOB, note)) is owner
    src = pathlib.Path(keygate.__file__).parent
    assert not [p.name for p in src.rglob("*.py") if 'note.lower().startswith("owner' in p.read_text(encoding="utf-8")]
