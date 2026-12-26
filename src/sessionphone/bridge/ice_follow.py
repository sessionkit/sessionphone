"""A caller who changes networks in a call is followed to his new path.

WHY. A phone that leaves its Wi-Fi goes on by the mobile network: another path of
the same call, through a relay as a rule. aioice alone loses him there, in three
ways, and then nothing of ours reaches him and the call is dropped after 40 s:

- The path was in his offer, and had not answered yet when the call came up.
  aioice then ends its check, but leaves the path as if it were still being
  tried, so his own check on it never starts ours again. That is the ordinary
  case: home answers in milliseconds, a relay does not. So a check that was cut
  off is a failed one, once he is heard on that path.
- He called. Then the choice is his, and his phone says it by a check that names
  the path. Until 0.15.1 aioice did as he said last. Now it takes the path of the
  highest priority (RFC 8445, 8.1.1): his dead Wi-Fi. So the last one named has
  the call again.
- The bot called. Then the choice is ours, and aioice takes the highest priority
  here too. But his phone sends on one path only, the one it has chosen. So once
  our path has brought nothing for STILL seconds, we send where his sound (or its
  report, RTCP) comes from. NOT where his checks come from: a phone checks its
  spare paths all through the call, and a call that is well at home must not go
  out to a relay for that. And NOT at once: his phone follows our sound at once
  (libwebrtc, DATA_RECEIVED), so with both of us doing it neither decides, and a
  call that could come home from the relay stays there, or jumps between the two.

HOW. It takes the place of three methods of aioice's Connection and calls the
originals. That, the private `_check_list` and `_nominated`, and `task`, which is
None on a path whose check came to its end, stand on the pin aioice==0.15.1: a pin
bump must read ice.py again. aiortc gives a connection one component, so the
first path named completes the call. After that, aioice writes no line of a
call's paths (ice_checks.py), so a path taken up again is not in its counts.
tests/bridge/test_ice_follow.py drives real Connections.
"""
import time

import aioice.ice

from sessionphone.bridge import ice_retry

State = aioice.ice.CandidatePair.State
STILL = 1.0

_check_incoming = ice_retry.check_incoming          # by name: whoever is imported first, both halves stay
_check_complete = aioice.ice.Connection.check_complete
_pair_data_received = aioice.ice.Connection.pair_data_received


def _path(self, protocol, addr):
    for pair in self._check_list:
        if pair.protocol is protocol and pair.remote_addr == addr:
            return pair


def _good(pair):
    return pair is not None and pair.nominated and pair.state == State.SUCCEEDED


def check_incoming(self, message, addr, protocol):
    pair = _path(self, protocol, addr)
    if pair is not None and pair.task is not None and pair.task.done():
        pair.task, pair.state = None, State.FAILED
    _check_incoming(self, message, addr, protocol)


def check_complete(self, pair):
    _check_complete(self, pair)
    if not self.ice_controlling and _good(pair):
        self._nominated[pair.component] = pair


def pair_data_received(self, protocol, addr, size):
    has = self._nominated.get(protocol.local_candidate.component)
    if self.ice_controlling and has is not None:
        now = time.monotonic()
        path, heard = getattr(self, "_our_path_heard", (None, 0))
        if path is not has or (has.protocol is protocol and has.remote_addr == addr):
            self._our_path_heard = has, now         # a path just taken has its STILL seconds, too
        elif now - heard > STILL:
            pair = _path(self, protocol, addr)
            if _good(pair):
                self._nominated[pair.component] = pair
    _pair_data_received(self, protocol, addr, size)


def install():
    aioice.ice.Connection.check_incoming = check_incoming
    aioice.ice.Connection.check_complete = check_complete
    aioice.ice.Connection.pair_data_received = pair_data_received
