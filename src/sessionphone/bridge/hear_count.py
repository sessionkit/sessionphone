"""What was missing of the caller's sound: one line when a call ends.

WHY. The bot hears through aiortc's buffer of 16 packets, 20 ms each. When one
packet is lost, the buffer waits until it is full, a third of a second. Then it
throws out the hole and the good packet before it, and gives out the rest at
once. (Before 1.17.0 it threw out four good ones, and stayed behind for the rest
of the call.) What goes missing is the caller's speech, so our words of it get
worse. Nothing in the log said how often that happens.

    his sound: 5210 packets, 12 lost (3 of them came too late), 11 good ones
    thrown away; 0.08 s behind at first, 0.08 s at the end

NOTHING CHANGES in what the bot hears: CountedBuffer is aiortc's own buffer,
which counts what goes in and what comes out. Counts and seconds only, never an
address.

HOW. aiortc's receiver makes its buffer by the name JitterBuffer in its own
module; install() puts ours in that place, for sound and not for video. said()
reads the receiver's private `__jitter_buffer`. Both stand on the pin
aiortc==1.18.0: a pin bump must read jitterbuffer.py and rtcrtpreceiver.py
again. tests/bridge/test_hear_count.py compares it with the original.
"""
from aiortc import rtcrtpreceiver
from aiortc.jitterbuffer import JitterBuffer
from aiortc.utils import uint16_add

PACKET_S = 0.02     # one packet of a phone's sound
NEW_COUNT = 3000    # a jump of a minute: he began his count again, for no call lives through such a hole


class CountedBuffer(JitterBuffer):
    def __init__(self, capacity, prefetch=0, is_video=False):
        super().__init__(capacity, prefetch, is_video)
        self.got = self.lost = self.late = self.thrown = 0
        self.newest = None                          # the highest number seen
        self.first_behind = self.behind = None      # packets between that and the one given out
        self._gave = 0

    def _held(self):
        return sum(p is not None for p in self._packets)

    def _remove_frames(self, keep):
        held = self._held()
        frames = super()._remove_frames(keep)
        self._gave += held - self._held()           # one packet can bring two of these
        return frames

    def add(self, packet, retransmitted=False):
        n, was, held = packet.sequence_number, self._origin, self._held()
        there = self._packets[n % self._capacity]
        again = there is not None and there.sequence_number == n
        self._gave = 0
        self.got += not again
        out = super().add(packet, retransmitted)
        moved = 0 if was is None else uint16_add(self._origin, -was)
        if was is not None and not moved and uint16_add(n, -was) > 0x7FFF:
            self.late += 1                          # refused: its place is gone
            return out
        if moved > NEW_COUNT:                       # forward, or back past zero
            moved, self.newest = 0, None
        gone = held + (not again) - self._held() - self._gave
        self.thrown += gone
        self.lost += max(0, moved - gone - self._gave)
        if self.newest is None or uint16_add(n, -self.newest) <= 0x7FFF:
            self.newest = n
        if self._gave:
            self.behind = uint16_add(self.newest, -self._origin) + 1
            if self.first_behind is None:
                self.first_behind = self.behind
        return out

    def line(self):
        late = min(self.late, self.lost)            # one that came twice can be late and not lost
        late = f" ({late} of them came too late)" if late else ""
        if self.behind is None:
            return f"his sound: {self.got} packets, none given out"
        return (f"his sound: {self.got} packets, {self.lost} lost{late}, {self.thrown} good ones "
                f"thrown away; {self.first_behind * PACKET_S:.2f} s behind at first, "
                f"{self.behind * PACKET_S:.2f} s at the end")


def _buffer(capacity, prefetch=0, is_video=False):
    return (JitterBuffer if is_video else CountedBuffer)(capacity, prefetch, is_video)


def install():
    rtcrtpreceiver.JitterBuffer = _buffer


def said(pc):
    """The line of this call, or None when no sound came. Never raises."""
    try:
        for r in pc.getReceivers():
            b = getattr(r, "_RTCRtpReceiver__jitter_buffer", None)
            if isinstance(b, CountedBuffer) and b.got:
                return b.line()
    except Exception as e:  # noqa: BLE001 - a log line must never break a call
        return f"his sound: not counted ({type(e).__name__})"
    return None
