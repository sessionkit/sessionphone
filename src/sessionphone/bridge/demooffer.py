"""What one caller's offer may ask of the demo.

Any stranger may ring it, all its calls share one loop, and an offer is a text
he writes himself. What he can make dear in it (measured 25 Dec 2026, aioice
0.10.2 and aiortc 1.15.0):

  addresses   aioice pairs each with each of ours and goes through the whole
              list for every pair: 2,000 in one offer held the loop 0.4 s,
              8,000 held it 5.6 s, and no other call was served meanwhile.
  lines       aiortc makes a track of every audio line, and each track gets a
              listener with speech-to-text of its own; a video line is decoded,
              frame by frame, and thrown away.
  length      its parser looks through all it has read for some lines: 64 KB
              took 68 ms.

So an offer past a limit here is not taken (past(), before the call has a
place), and of the lines of one that is, the first audio line and the data
channels are answered; the rest are answered `inactive`, which makes no track
and starts no decoder (taken()). Not refused: one app has sent two audio and
two video lines.

An address may also come later, over the call's data channel, or by itself, as
a check from a port that nobody named. All three ways end in aioice's
Connection, so they are counted there, together (install(), which democall.arm()
calls: a demo's process alone). Past the limit a new address is not taken; those
that were go on as before. This takes the place of two methods of aioice's,
which stands on the pin aioice==0.15.1: a pin bump must read ice.py again.

THE NUMBERS come from the 487 offers our bots had kept by 25 Dec 2026: at most
27 addresses, 5 lines and 12,814 characters. An app then sends them again over
the data channel, with those it has found since, 32 at most: one we have is not
counted twice.
"""
from __future__ import annotations

import aioice.ice

ADDRESSES_MAX = 60          # in an offer; and in a call, however they came
TOLD_MAX = 60               # addresses read from a call's data channel, new or not
LINES_MAX = 6               # its audio, video and data lines
CHARS_MAX = 24_000


def past(sdp: str) -> str | None:
    """Why this offer is not taken, or None. Its lines are cut as aiortc cuts them."""
    if len(sdp) > CHARS_MAX:
        return f"its offer has {len(sdp)} characters (the limit is {CHARS_MAX})"
    lines = sdp.splitlines()
    for what, begins, most in (("addresses", "a=candidate", ADDRESSES_MAX), ("lines", "m=", LINES_MAX)):
        n = sum(line.startswith(begins) for line in lines)
        if n > most:
            return f"its offer has {n} {what} (the limit is {most})"
    return None


def taken(sdp: str) -> str:
    """The offer as the demo takes it: its first audio line and its data
    channels, and every other line inactive. The direction is written last in
    its section, for the last one said is the one that holds."""
    out, heard, off = [], False, False
    for line in sdp.splitlines():
        if line.startswith("m="):
            if off:
                out.append("a=inactive")
            kind = line[2:].split(" ")[0]
            off = kind == "video" or (kind == "audio" and heard)
            heard = heard or kind == "audio"
        out.append(line)
    if off:
        out.append("a=inactive")
    return "\r\n".join(out) + "\r\n"


def _has(connection, host, port):
    # aioice keeps the name of one that called itself NAME.local, and its IP beside it
    return any(host in (c.host, c._network_host) and c.port == port for c in connection._remote_candidates)


def _full(connection):
    return len(connection._remote_candidates) >= ADDRESSES_MAX


def counted(add, check):
    """aioice's ADD and CHECK, each for no more than ADDRESSES_MAX addresses of a call."""
    async def add_remote_candidate(self, remote_candidate):
        # None is the end of the list, and is always heard
        if remote_candidate is not None and (
                _full(self) or _has(self, remote_candidate.host, remote_candidate.port)):
            return
        await add(self, remote_candidate)

    def check_incoming(self, message, addr, protocol):
        if _full(self) and not _has(self, *addr[:2]):
            return
        check(self, message, addr, protocol)

    add_remote_candidate.counted = True
    return add_remote_candidate, check_incoming


def install():
    c = aioice.ice.Connection
    if not hasattr(c.add_remote_candidate, "counted"):
        c.add_remote_candidate, c.check_incoming = counted(c.add_remote_candidate, c.check_incoming)
