"""nobody - a call or a message to an agent that isn't running is told so.

The bot answers whether or not an agent runs behind it. With none, a caller
was greeted and then heard nothing, and a message got no answer. So each
incoming call and message asks two questions of this machine, and only two
plain answers count:

1. sessionmail: does anybody hear the agent's box (DC_MAILTO)? Only its plain
   "nobody" counts (reach.unowned). Claude's own first questions (sign in,
   trust this folder) come before a session hears its box, so a window that
   waits at one of them is nobody as well. A box on another host, or one that
   was never made, is not judged.
2. sessiontools: did a session of that seat write in the last CHANGE_S seconds?
   Then the seat is changing over: one session ended and the next is coming up.

No tool, a timeout, or an answer this cannot read: it goes as it always did.

A call hears one sentence and ends. A message is mailed to the box all the
same, and is answered with one sentence, once: the next only when a session of
the seat has written since (answer()).

An agent that is there may still be unable to answer: at a question in its own
window it hears nothing until somebody presses there. waits() reads that from
sessiontools, and a call says so (calls.CallSession._waits_watch).

DC_NOBODY_LINE=off never asks any of this: for an agent that reads its box in
a way sessionmail does not know.

Not seen from here: a session that runs and is signed out.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping

from sessionphone import account, reach
from sessionphone.bridge import dc_env, seatmail

CHANGE_S = 120.0        # a seat whose last session wrote this recently is changing over
TIMEOUT_S = 15.0
WAITS = "waiting"       # `session list --json`: Claude Code's own word for a session at a question
NO_PAST = "no session is recorded as seat"      # `session list --past`: exit 1, the seat never ran here

ON = " on your Mac" if sys.platform == "darwin" else ""     # the box is on this host (gone), so the agent is too
OWNER_LINE = f"Your agent isn't running. Start it{ON}, then call again."
OTHERS_LINE = "{name} isn't here right now."
# No promise that it will be read: a new session is told only of mail that comes after it.
OWNER_TEXT = f"Your agent isn't running. Start it{ON}, then write again."
OTHERS_TEXT = "{name} isn't here right now. Please write again later."
# At a question in its window. Claude also waits there with one of its own, so no "Yes" is asked for.
OWNER_WAITS = f"I'm waiting for your answer in my window{',' if ON else ''}{ON}."
OTHERS_WAITS = "I have to wait for something here. It may take a while."
TOLD = ".nobody-told"       # in the outbox: chat id -> when it was told so

RUN = subprocess.run


def gone(log: Callable[[str], None], environ: Mapping[str, str] | None = None) -> bool:
    """Is there plainly nobody behind the agent's box? Never raises."""
    return gone_since(log, environ) is not None


def gone_since(log: Callable[[str], None], environ: Mapping[str, str] | None = None) -> float | None:
    """When the seat's last session last wrote (0.0: it never did), if there is
    plainly nobody behind the agent's box now; else None. Never raises."""
    e = os.environ if environ is None else environ
    try:
        address = dc_env.MAILTO
        box = address.partition("@")[0].strip().lower()
        exe = seatmail.MESSAGE or seatmail.resolve_message(e)
        if not box or exe is None or not seatmail.on_host(address, e) or not seatmail.box_there(address, e):
            return None
        # a box with a tag (`ada+phone`) falls through to the seat `ada`, whose sessions sessionmail counts,
        # and sessiontools keeps, under the bare name alone
        if not all(reach.unowned(b, e, seatmail.child_env(e), exe) for b in seatmail.cc_boxes(box)):
            return None
        wrote = last_wrote(box.partition("+")[0], beside(exe, e))
        if wrote is None or time.time() - wrote < CHANGE_S:
            log(f"nobody hears box {box} now, but its seat had a session just before (or cannot be asked): "
                "nothing is said")
            return None
        return wrote
    except Exception as x:  # noqa: BLE001 - a question never keeps a call
        log(f"could not ask who hears the agent's box: {x!r}")
        return None


def waits(log: Callable[[str], None], environ: Mapping[str, str] | None = None) -> bool:
    """Does the agent sit at a question in its own window, such as Claude's "Do
    you want to proceed?"? True only when every live session of its seat does.
    Never raises."""
    e = os.environ if environ is None else environ
    try:
        address = dc_env.MAILTO
        seat = address.partition("@")[0].partition("+")[0].strip().lower()
        exe = seatmail.MESSAGE or seatmail.resolve_message(e)
        if not seat or exe is None or not seatmail.on_host(address, e):
            return False
        env = {**beside(exe, e), "SESSION_LIST_FRESH": "1"}     # not a snapshot from before he spoke
        session = shutil.which("session", path=env["PATH"])
        if session is None:
            return False
        r = RUN([session, "list", "--json", "--no-context"], capture_output=True, text=True, timeout=TIMEOUT_S,
                check=False, stdin=subprocess.DEVNULL, env=env)
        states = [row.get("status") for row in json.loads(r.stdout) if row.get("seat") == seat]
        return r.returncode == 0 and bool(states) and all(s == WAITS for s in states)
    except Exception as x:  # noqa: BLE001 - a question never breaks a call
        log(f"could not ask whether the agent waits at its window: {x!r}")
        return False


def beside(exe: str, environ: Mapping[str, str]) -> dict[str, str]:
    """ENVIRON with EXE's own directory first on PATH: launchd gives the bot a
    short PATH, and the kit's `session` lies beside the `message` install named."""
    path = environ.get("PATH", os.defpath)
    return {**environ, "PATH": os.pathsep.join(p for p in (os.path.dirname(exe), path) if p)}


def last_wrote(seat: str, environ: Mapping[str, str]) -> float | None:
    """When a session of SEAT last wrote its log, 0.0 when none ever did; None
    when that cannot be told: then nobody is told that the agent is gone."""
    exe = shutil.which("session", path=environ.get("PATH", os.defpath))
    if exe is None:
        return None
    try:
        r = RUN([exe, "list", "--past", seat, "--json"], capture_output=True, text=True, timeout=TIMEOUT_S,
                check=False, stdin=subprocess.DEVNULL, env=dict(environ))
        if r.returncode != 0:
            return 0.0 if NO_PAST in (r.stderr or "") + (r.stdout or "") else None
        return max((float(row.get("last_write") or 0) for row in json.loads(r.stdout)), default=0.0)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        return None


def line(who: str, *, written: bool = False) -> str:
    """What the person at address WHO hears on a call, or reads when WRITTEN.
    What runs on the owner's machine is the owner's to know."""
    owner = account.read_owner(dc_env.callers_file())
    if owner and who.strip().lower() == owner:
        return OWNER_TEXT if written else OWNER_LINE
    return (OTHERS_TEXT if written else OTHERS_LINE).format(name=dc_env.GREETING_NAME)


def waits_line(who: str) -> str:
    """What the caller at address WHO hears while waits() holds."""
    return OWNER_WAITS if who.strip().lower() == account.read_owner(dc_env.callers_file()) else OTHERS_WAITS


_ONE = threading.Lock()     # two messages at once are one sentence


def answer(chat_id: int, who: str, outbox: pathlib.Path, post: Callable[[str], bool],
           log: Callable[[str], None], environ: Mapping[str, str] | None = None) -> bool:
    """A message came into CHAT_ID from address WHO: with nobody there, POST one
    sentence. Once, kept in OUTBOX over the bot's restarts: said again only when
    a session of the seat has written since. -> True when it was posted now.
    Never raises; a sentence that was not posted is tried at the next message."""
    try:
        with _ONE:
            wrote = gone_since(log, environ)
            if wrote is None:
                return False
            told = _told(outbox)
            if wrote <= told.get(str(chat_id), -1.0):
                return False
            if not post(line(who, written=True)):
                return False
            told[str(chat_id)] = time.time()
            part = outbox / f"{TOLD}.part"
            part.write_text(json.dumps(told), encoding="utf-8")
            os.replace(part, outbox / TOLD)
        log(f"nobody hears the agent's box: chat {chat_id} was told so")
        return True
    except Exception as x:  # noqa: BLE001 - the message itself is in the box
        log(f"could not say that no agent is running: {x!r}")
        return False


def _told(outbox: pathlib.Path) -> dict[str, float]:
    """Who was told, and when. A file that is gone or broken: nobody was."""
    try:
        return {str(k): float(v) for k, v in json.loads((outbox / TOLD).read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
