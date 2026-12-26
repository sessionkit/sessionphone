"""What reaches our relay from the relay's own address is let in and read.

WHY. A caller's app may get its relay path after its offer has gone. Then he
sends from the same server that lent us our port, by an address that no offer
named, and the server drops what we have not let in (45 packets of a call of
25 Dec 2026, which stayed at `checking`, silent, till he hung up). So when the
server lends us a port, it is told to let its own address in too.

It is told again every four minutes, for a permission lasts five (RFC 8656, 9).
Asked once, a caller who left his Wi-Fi after the fifth minute was never heard:
his new way in is a relay port, as a rule on this same server (trial through our
relay, 27 Dec 2026: followed 5 s into the call, lost 330 s into it).

It hands such a packet on as a Data indication (RFC 8656, 11). aioice reads one
only from an IP that has a channel (0.11.0 on), and this one has none till we
have answered it. So its IP is put among those that have, under port 0, which is
nobody's: aioice looks for the IP alone there, and for a whole address when it
sends. Then the rest is aioice's own: the caller's check names a new remote
candidate (`prflx`), ours goes back to it, and that binds a channel.

A caller whose router gives him another PORT than he named comes by an IP that
has a channel: aioice reads him itself, and that half of this module is gone.

A stranger gets no further by this: a check without the call's password is
refused, as one that comes straight to a home address is.

HOW. It takes the place of one method of aioice's TurnClientMixin and calls the
original. That stands on the pin aioice==0.15.1: a pin bump must read turn.py
again (tests/bridge/test_relay_unnamed.py says so).
"""
import asyncio
import contextlib

from aioice import stun, turn

ALLOW_S = 10.0          # a permission is asked for so long, and so long after a refusal it is asked again
AGAIN_S = 240.0         # a permission lasts 300 s

_refresh = turn.TurnClientMixin.refresh


async def _let_in(self):
    self.peer_to_channel[(self.relayed_address[0], 0)] = 0
    while True:
        ask = stun.Message(message_method=stun.Method.CREATE_PERMISSION, message_class=stun.Class.REQUEST)
        ask.attributes["XOR-PEER-ADDRESS"] = self.relayed_address
        wait = ALLOW_S
        # Refused, or no answer: the ways he did name are as open as before.
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.request_with_retry(ask), ALLOW_S)
            wait = AGAIN_S
        await asyncio.sleep(wait)


async def refresh(self, time_to_expiry):
    """aioice starts this when the port is lent, and ends it with the port."""
    asks = asyncio.create_task(_let_in(self))
    try:
        await _refresh(self, time_to_expiry)
    finally:
        asks.cancel()


def install():
    turn.TurnClientMixin.refresh = refresh
