"""A packet whose parameter list lies about its lengths is refused, by aiortc
itself from 1.17.0 on. In 1.15.0 a length of 0 was read for ever, and one such
packet stopped every call of a bot: a pin must never go back behind that.

aiortc's own parser and its own transport, given real packets. A parse that does
not end is stopped by an alarm, so that it fails here and does not hang the run.
"""
import asyncio
import signal
import struct

import pytest
from aiortc import rtcsctptransport as sctp

INIT, INIT_ACK, HEARTBEAT, HEARTBEAT_ACK = 1, 2, 4, 5
FIXED = struct.pack("!LLHHL", 1, 131072, 65535, 65535, 1)     # what an INIT says before its list


@pytest.fixture(autouse=True)
def _it_ends():
    def late(*_):
        raise AssertionError("the parse did not end")

    was = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 2)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, was)


def packet(kind, params, tag=0):
    body = (FIXED if kind in (INIT, INIT_ACK) else b"") + params
    chunk = struct.pack("!BBH", kind, 0, len(body) + 4) + body + bytes(-len(body) % 4)
    head = struct.pack("!HHL", 5000, 5000, tag)
    return head + struct.pack("<L", sctp.crc32c(head + bytes(4) + chunk)) + chunk


def param(kind, length, value=b""):
    return struct.pack("!HH", kind, length) + value


# the last one's padding is not counted in the chunk's length (RFC 9260, 3.2)
GOOD = param(0xC000, 4) + param(0x8008, 6, b"\x82\xc0") + bytes(2) + param(7, 8, b"abcd") + param(8, 5, b"e")
BAD = {
    "nought": param(7, 0),
    "less than its header": param(7, 3),
    "nought, after a good one": param(7, 8, b"abcd") + param(7, 0),
    "past the end": param(7, 9, b"abcd"),
}


@pytest.mark.parametrize("kind", [INIT, INIT_ACK, HEARTBEAT, HEARTBEAT_ACK])
def test_a_good_list_is_read_as_before(kind):
    *_, (chunk,) = sctp.parse_packet(packet(kind, GOOD))
    assert chunk.params == [(0xC000, b""), (0x8008, b"\x82\xc0"), (7, b"abcd"), (8, b"e")]


@pytest.mark.parametrize("kind", [INIT, INIT_ACK, HEARTBEAT, HEARTBEAT_ACK])
@pytest.mark.parametrize("params", BAD.values(), ids=BAD)
def test_a_length_that_lies_is_refused(kind, params):
    with pytest.raises(ValueError, match="invalid length"):
        sctp.parse_packet(packet(kind, params))


def test_the_transport_drops_it_and_reads_the_next():
    """`_handle_data` is where a caller's packet comes in: the bad one is
    dropped before a chunk of it is handled, and the call goes on."""
    class Transport:
        _local_verification_tag, _sack_needed, _association_state, got = 9, False, None, []

        async def _receive_chunk(self, chunk):
            self.got.append(type(chunk).__name__)

    t = Transport()

    async def go():
        for data in (packet(INIT, BAD["nought"]), packet(HEARTBEAT, GOOD, tag=9)):
            await sctp.RTCSctpTransport._handle_data(t, data)

    asyncio.run(go())
    assert t.got == ["HeartbeatChunk"]
