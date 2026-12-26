"""Which Session View he last opened in each chat: xdc-open.json.

The file sits beside the channels list; the bot is its only writer:
{"v": 1, "open": {"<chat id>": {"msg": <msg id>, "at": <seconds>}}}

Standard library only; this module imports nothing from sessionphone.
"""
import contextlib
import json
import os
import pathlib
import queue
import threading

FILE = "xdc-open.json"
KEEP = 50       # chats kept; the oldest opening goes first
NAME = "session view"


def is_session_view(name) -> bool:
    """"Session View" in any case, alone or followed by a colon and anything:
    the rule both apps have (isSessionView, SessionViewXdc.isOurs)."""
    if not isinstance(name, str):
        return False
    low = name.lower()
    return low == NAME or low.startswith(NAME + ":")


def path_beside(channels_path) -> pathlib.Path:
    return pathlib.Path(channels_path).parent / FILE


def _read(path: pathlib.Path) -> dict:
    """The file's entries; {} when it is missing, will not parse or is another v."""
    try:
        rec = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    if not isinstance(rec, dict) or rec.get("v") != 1 or not isinstance(rec.get("open"), dict):
        return {}
    return {chat: e for chat, e in rec["open"].items()
            if isinstance(e, dict) and type(e.get("msg")) is int and type(e.get("at")) is int}


def note_opened(path, chat_id, msg_id, now) -> bool:
    """Write that MSG_ID was opened in CHAT_ID at NOW: the file whole, beside
    it and then os.replace, 0600. -> True. An OSError is the caller's."""
    path = pathlib.Path(path)
    chats = _read(path)
    chats.pop(str(chat_id), None)
    newest = sorted(chats.items(), key=lambda kv: kv[1]["at"], reverse=True)[:KEEP - 1]
    rec = {"v": 1, "open": {**dict(newest), str(chat_id): {"msg": int(msg_id), "at": int(now)}}}
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json.dumps(rec, indent=1) + "\n").encode("utf-8"))
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        os.replace(part, path)
    except OSError:
        with contextlib.suppress(OSError):
            part.unlink()
        raise
    return True


class Openings:
    """What the event loop heard, worked off by a thread of its own: act(account,
    mid, at) asks the core which app it is, and a slow core must not hold up the
    loop, where his calls come in. In order, so the last opening is the one kept.
    The thread starts with the first opening; ACT handles its own failures."""

    def __init__(self, act):
        self.act, self.q, self.lock, self.thread = act, queue.SimpleQueue(), threading.Lock(), None

    def heard(self, account, mid, at) -> None:
        self.q.put((account, mid, at))
        with self.lock:
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self.loop, name="xdc-open", daemon=True)
                self.thread.start()

    def loop(self) -> None:
        while True:
            self.act(*self.q.get())
