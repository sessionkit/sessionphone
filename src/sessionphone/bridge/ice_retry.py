"""A call's connectivity checks: each path is tried again every second while the
call connects, and at once when the caller's own check comes in on it.

WHY. aioice sends a check once, then waits RETRY_RTO, twice that, four times
that, and so on. calls.py sets RETRY_RTO to 2 s, for a relay's round trip, so
the tries went out at 0, 2, 6 and 14 s. The one who calls is not there yet at
the first of them: our answer goes to him by mail, 2 to 5 s. Through a relay, a
try before he is there is lost, for his relay lets nothing in from an address he
has not asked for. So the third try won: 7 of 7 calls to a bot whose home paths
a firewall shuts took 6.8 to 7.0 s to connect (25 Dec 2026).

Two changes, both while the call connects and not after:

- EVERY_S between two tries on a path, never longer. A path is given up as late
  as aioice gives it up: 127 RETRY_RTOs, 254 s at 2 s.
- The caller's check on a path means that he is there and the way is open: ours
  goes again at once, though never within AGAIN_S of the last on that path, for
  a caller checks many times a second. RFC 8445, 7.3.1.4, asks for this; aioice
  0.15.1 does it only for a path that waits or has failed (check_incoming).

NOT changed, and still aioice's own transaction under RETRY_RTO: the consent
check of a call that runs (one try, for which the 2 s was set), the question to a
STUN server, the talk with a TURN server, and a check that begins after the call
has connected.

HOW. It takes the place of two methods of aioice's classes, StunProtocol.request
and Connection.check_incoming, and calls the originals. That, and the private
`_check_list_done`, stand on the pin aioice==0.15.1: a pin bump must read ice.py
again. An answer counts only when it is signed with the call's password, as in
aioice's own transaction (stun.py, 0.13.0 on): what stands in its place must look
too. tests/bridge/test_ice_retry.py drives real Connections.
"""
import asyncio

import aioice.ice
from aioice import stun

EVERY_S = 1.0
AGAIN_S = 0.2


def gives_up_s():
    """How long aioice tries a path that nobody answers on."""
    return stun.RETRY_RTO * (2 ** (stun.RETRY_MAX + 1) - 1)


class Check:
    """One check of one path, where aioice has a stun.Transaction: run() gives the
    answer and where it came from, or raises a stun.TransactionError."""

    def __init__(self, request, addr, protocol, integrity_key):
        self.request, self.addr, self.protocol, self.key = request, addr, protocol, integrity_key
        self.loop = asyncio.get_running_loop()
        self.answer = self.loop.create_future()
        self.every = min(EVERY_S, stun.RETRY_RTO)
        self.ends = self.loop.time() + gives_up_s()
        self.sent = self.timer = None

    def response_received(self, message, addr):
        if self.answer.done() or not message.check_message_integrity(self.key):
            return
        if message.message_class == stun.Class.RESPONSE:
            self.answer.set_result((message, addr))
        else:
            self.answer.set_exception(stun.TransactionFailed(message))

    async def run(self):
        try:
            self.send()
            return await self.answer
        finally:
            if self.timer is not None:
                self.timer.cancel()

    def send(self):
        now = self.loop.time()
        if now >= self.ends:
            if not self.answer.done():
                self.answer.set_exception(stun.TransactionTimeout())
            return
        self.sent = now
        self.timer = self.loop.call_at(min(now + self.every, self.ends), self.send)
        self.protocol.send_stun(self.request, self.addr)

    def again(self):
        """Try now, or AGAIN_S after the last try when that is later."""
        self.timer.cancel()
        self.timer = self.loop.call_at(self.sent + AGAIN_S, self.send)


_request = aioice.ice.StunProtocol.request
_check_incoming = aioice.ice.Connection.check_incoming


async def request(self, request, addr, integrity_key=None, retransmissions=None):
    # No key: a STUN server is asked. A count of tries: the consent check.
    if integrity_key is None or retransmissions is not None or self.receiver._check_list_done:
        return await _request(self, request, addr, integrity_key=integrity_key,
                              retransmissions=retransmissions)
    request.add_message_integrity(integrity_key)
    check = self.transactions[request.transaction_id] = Check(request, addr, self, integrity_key)
    try:
        return await check.run()
    finally:
        del self.transactions[request.transaction_id]


def check_incoming(self, message, addr, protocol):
    _check_incoming(self, message, addr, protocol)
    for t in protocol.transactions.values():
        if isinstance(t, Check) and t.addr == addr:
            t.again()


def install():
    aioice.ice.StunProtocol.request = request
    aioice.ice.Connection.check_incoming = check_incoming
