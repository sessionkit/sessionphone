"""When a call counts as live: the one rule the chat verbs (calls.py) and the
call sockets' probe (mouthleg.py) both ask. A call is OPEN while it has a peer
connection; it is LIVE when it is open and the caller was heard lately. Nothing
is remembered: a frame that comes back makes the call live at the next ask."""

# A connected call with no audio from the caller for this long no longer
# counts as live: dc-say, dc-invite and `dc-say --call` pass it by, a new
# call or a dial in its chat is not blocked by it, and the mouth's probe
# lists it as silent. A phone sends audio while
# its caller is quiet or muted (Opus DTX still sends a packet every few
# hundred ms), so minutes with no frame at all is a dead line: the call that
# lived 136 min had none after its second minute. The call is NOT ended here:
# a silent call whose connection is still up stays open until dc-hangup ends
# it. A connection that dies is ended in the core by its close (PHONE-299,
# dead-call-end), so the caller's app shows it over.
LIVE_SILENT_S = 300.0


def silent_for(s, now):
    """Seconds since the caller's last audio on a connected call (since the
    open, if none came yet); None while it is still connecting."""
    if not getattr(s, "connected", False):
        return None
    heard = getattr(s, "last_heard", None) or getattr(s, "started", None)
    return None if heard is None else now - heard


def is_live(s, now) -> bool:
    """Open, and not silent for over LIVE_SILENT_S. A call still connecting
    (or one with no `connected` at all) is live while it is open."""
    if not getattr(s, "pc", None):
        return False
    quiet = silent_for(s, now)
    return quiet is None or quiet <= LIVE_SILENT_S
