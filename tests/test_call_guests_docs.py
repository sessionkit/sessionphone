"""A guest on a call: the skill names the way in, and the page has the steps.

Seats kept working out, slowly, how to invite an agent into a live call,
how the guest hears it, and how it speaks in its own voice, then forgot,
because the skill named none of it.
These pin the commands so the skill and its page keep them.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills" / "sessionphone" / "SKILL.md"
PAGE = ROOT / "docs" / "call-guests.md"


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    nxt = re.search(r"^## ", text[start + len(heading):], re.MULTILINE)
    return text[start:start + len(heading) + nxt.start()] if nxt else text[start:]


def test_the_skill_says_how_to_invite_hear_and_speak():
    guests = _section(SKILL.read_text(encoding="utf-8"), "## Guests heard on a call")
    assert "dc-invite CHAT ADDRESS" in guests
    assert "pager rule add 'wake x-delta-chat-kind:call'" in guests
    assert 'mouth say --device call:N "text"' in guests
    assert "mouth devices" in guests


def test_the_description_names_a_call_guest():
    head = SKILL.read_text(encoding="utf-8").split("\n---\n", 1)[0]
    assert "invite an agent into a live" in head


def test_the_page_has_the_invite_and_the_join_steps():
    text = PAGE.read_text(encoding="utf-8")
    invite = _section(text, "## Inviting a guest: the holder's seat")
    join = _section(text, "## Joining as a guest: your seat")
    assert "dc-invite CHAT ADDRESS" in invite
    assert "pager rule add 'wake x-delta-chat-kind:call'" in join
    assert "mouth devices" in join
    assert 'mouth say --device call:N "text"' in join
