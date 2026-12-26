"""demo.py - the demo profile: any stranger may chat with it and ring it.

Every other profile is built to keep strangers out: the private one holds a
stranger's first message as a flagged request, the public one passes only its
channels.txt, and a call rings through only from callers.txt. This profile
lets everyone in, so it holds nothing a stranger could reach:

  no seat      nothing is mailed, to an agent or to anyone. It runs none of
               the bot's own start (no `message` binary, no signer, no box, no
               spool), and seatmail.send_args refuses every send under this
               profile, whatever path asks.
  no model     the chat reply is REPLY, a constant. A call hears GREETING,
               then "I heard: ..." for each thing said (bridge/democall.py).
               The sample session it sends (below) is a constant too.
  no tools     no outbox is read, so no dc-* job can make it send. No webxdc,
               no reaction, no file and no voice note is read.
  no settings  it refuses to start when the environment sets any DC_ name
               outside ALLOWED: a setting that opens a side door on another
               profile (DC_HEARD, DC_EARS, DC_XDC_IN, DC_ANSWER=ring) is a
               refusal here, never a door.
  one road     everything it sends goes by the gate DC_GATE names, on this
               machine, to the one relay the gate knows (bridge/demogate.py).
               It refuses to start with no gate there, or with another
               server in its place (bridge/demoroad.py).
  no mistake   it refuses to start on a root that holds a callers.txt or a
               channels.txt: those are a real bot's, and a real bot's root
               never runs open. The private and public profiles do not read
               this module's switches; they are unchanged.

WHAT OF A STRANGER'S THIS PROCESS READS. A chat message: its chat's kind
(1:1 or not), whether the chat is a request, whether the message came
encrypted, and whether the sender is a bot. Never its text, its file or its
sender's name or address. A call: its audio,
to the speech-to-text server and back as speech into the same call
(democall.py says where each byte goes). bot.log names chats and calls by
number only. A call's lines there keep a count of characters in place of the
words (democall.quiet, by the line's first word: best effort).

WHAT IT KEEPS. A chat and its contact (the stranger's address, in core's
database) are deleted FORGET_S after the chat's last message or call: the
limits are counted by chat, so they need it that long and no longer (Known,
sweep). A chat that came with no message is deleted FORGET_S after the first
sweep that lists it: core makes a chat by itself when a stranger joins by the
invite link, and says so in no event this module reads. A chat the demo never
took is deleted at once: a group, and a first message that is not encrypted.

What core keeps that no sweep can list is deleted at the next start, with
every chat (wipe): a blocked chat and its contact, which a join that was begun
and never finished leaves; a contact no chat holds; a group's past members.
Three of core's tables no wipe reaches: a stranger's key, which has his address
in it, and a row for each time he opened an app. A start empties those itself,
before core opens them (empty_left). So that this start comes, the demo ends itself RESTART_S after its start, once
no call is up: it is made to run under launchd, which starts it again.

The account also deletes every message from this device six minutes after it
arrives (core's delete_device_after, set at each start; the start is refused
if core will not take it). A call's folder is removed at hang-up.

THE SAMPLE SESSION. The first fixed text a chat gets carries a small app, the
Session View, with one update of made-up events (SESSION): what a person sees
of an agent of his own. Text, app and update are one message, so one mail and
one answer to the limits (say). The app is built once, at the start, into the
demo's own folder (make_sample). A person who opens it can send updates back,
as in any app: no event this module reads names them, none is answered, and
core drops them with the message, six minutes on. This account never joins
the app's live channel.

A stranger's files are core's to keep: it takes them away on a clock of its
own, not when their chat goes. So each sweep empties the files in core's
folder over BLOB_KEEP_S old, and a start empties them all (empty_blobs). The
file itself stays, with nothing in it: core fails to read a message whose
file is gone. Core's copy of the sample app keeps the built file's own date,
so it looks old at once: a sweep empties under the lock a send holds.

WHAT A STRANGER CAN FILL. Core gives room back only while it is online, and
needs as much free room for it as the messages took: on a volume much over
half full it never does, and on a full one it cannot open its database. So
the demo runs on a small volume of its own (volume_problem) and ends itself
with FULL_EXIT at FULL of it: the start that follows deletes everything, and
has the room to. How full the volume is refuses no start. A start cuts
bot.log to its last LOG_KEEP bytes too.

NOT THIS MODULE'S: THE INVITE LINK'S OWN JOIN. Core runs the join handshake
by itself. Its first step is taken unencrypted, from any address, when it
carries the number in the public link, and core may answer it with one mail
to that address. No limit here counts that mail; the relay's own is its cap.

ONLY AN ENCRYPTED MESSAGE IS ANSWERED (the snapshot's show_padlock; a
snapshot without the field is not encrypted). A reply to a message that is
not encrypted is mail to an address anyone can forge. Such a message is not
marked seen either, so no read receipt goes out for it.

It runs as `sessionphone bot run` with DC_PROFILE=demo, on a root of its own:
bot.main() hands over here before any of its own checks. Its account is the
one `DC_PROFILE=demo sessionphone setup` makes, in <root>/demo/accounts.

This module imports nothing from the media pack, so the bot can ask is_demo()
on the light core; the call side is imported only when a demo starts.
"""
from __future__ import annotations

import collections
import contextlib
import os
import pathlib
import resource
import signal
import sqlite3
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from typing import NamedTuple

from sessionphone import displayname
from sessionphone.bridge import demoroad

NAME = "demo"       # DC_PROFILE's value: the one switch. bot.main() and seatmail read it here.
SHOWN = "Polly"     # what a caller's chat list calls it, and the end (n=) of its invite: named()

# The only chat reply. It never carries a word of the message it answers.
REPLY = ("Hi, this is the VoiceMode demo. VoiceMode lets you talk with your own "
         "coding agent by voice, from your phone, your Mac or your car. I am a "
         "demo with no agent behind me, so this is all I say in chat. Tap the "
         "call button to call me: I will say back what I hear, so you can check "
         "both directions. A call ends after three minutes.")

# What whoever joined by the invite link reads first: core's own chat is empty,
# and says nothing of what to press. Not REPLY, so a first text is still answered.
WELCOME = ("Hi, this is the VoiceMode demo. Tap the call button to call me, and "
           "I will say back what I hear. Or write me a line.")
WELCOME_ALL_PER_MIN = 10        # the relay takes 60 mails a minute from one account, and a join is two already
WELCOME_ALL_PER_HOUR = 500      # democall.CALLS_PER_HOUR is 600, and most callers are new

# Said after either, when the sample session goes with it. The app shows as a
# tab in one client and as a card in another, so it names neither.
SAMPLE = (" With this comes a sample session, made up, to show you how an "
          "agent's work looks.")
SAMPLE_TITLE = "Sample session"
SAMPLE_FILE = "sample-session.xdc"      # in the demo's own folder: make_sample()

# The one update the sample app is sent with: view/follower.py's kept update.
SESSION = {"kind": "events-state", "v": 1, "seq": 1, "title": SAMPLE_TITLE, "context_pct": 18, "events": [
    {"type": "reply", "text": "This is a sample session. With an agent of your own, this page shows your "
                              "agent's work as it happens."},
    {"type": "prompt", "text": "Can you make a small tide app for my swimming group?"},
    {"type": "step", "kind": "read", "label": "Read tides.csv"},
    {"type": "step", "kind": "edit", "label": "Edit tide_table.py"},
    {"type": "step", "kind": "command", "label": "pytest -q"},
    {"type": "reply", "text": "Done. All 48 tests pass. I also found the tide table an hour out, and fixed it."},
    {"type": "prompt", "text": "Which day is best?"},
    {"type": "step", "kind": "edit", "label": "Edit week.svg"},
    {"type": "reply", "text": "Wednesday: high tide at seven, and light until nine."},
]}

# The account's status, set at each start. Its first words are bot.AGENT_MARK,
# which the VoiceMode app shows a contact as an agent by. Not core's bot flag:
# that one accepts every request by itself (settle).
STATUS = "Agent on VoiceMode. A sample agent."
STATUS_KEY = "selfstatus"

# One sender cannot make it talk without end, and two bots cannot ring each
# other for ever: a chat is answered at most once in REPLY_GAP_S and
# REPLY_PER_HOUR times an hour, and all chats together REPLY_ALL_PER_MIN times
# a minute and REPLY_ALL_PER_HOUR an hour (30 a minute all day is 43,200
# messages, past a relay's own limit, which would bar the account; 300 people
# who each write twice in one hour are answered). A message
# past a limit is marked seen and not answered.
REPLY_GAP_S = 20.0
REPLY_PER_HOUR = 12
REPLY_ALL_PER_MIN = 30
REPLY_ALL_PER_HOUR = 600

FILES_MAX = 1024        # files the demo's process may hold at once: more_files()

# How long a chat and its contact are kept. Every limit here and the calls'
# are counted by chat, and a chat deleted comes back under a new number with
# each limit fresh: so it is kept while a limit could still count it, an hour
# from its last message or call, and deleted then. SWEEP_S: how often the
# start's loop looks.
FORGET_S = 3600.0
SWEEP_S = 60.0
LAST_SPECIAL = 9            # core's own chats and contacts (self, info, device) have ids up to this

# What a run gathers that no sweep can list is deleted only by a start's wipe.
# So the demo ends itself RESTART_S after its start, at the first moment no
# call is up, with RESTART_EXIT: launchd (KeepAlive) starts it again. 1 is a
# crash, 2 a refusal to start, 3 the watchdog's "offline".
RESTART_S = 86400.0
RESTART_EXIT = 4

# The demo's volume. FULL is the used share at which it ends itself, seen on
# two looks in a row, FULL_LOOK_S apart, from FULL_FROM_S after it goes online:
# the start's own clearing takes up to twice the room for a moment. Measured
# 23 Dec 2026: from 0.45 core cleared itself in 2 s, from 0.75 never.
BLOB_KEEP_S = 60.0
FULL = 0.4
FULL_LOOK_S = 5.0
FULL_FROM_S = 20.0
FULL_EXIT = 5
# Core's tables that keep a stranger's rows for good: no chat's or contact's
# deletion, and no housekeeping, takes one (measured on core 2.69.0, 25 Dec 2026).
# In order: each realtime mail for an app, a relay address of the sender's own
# writing and as long as his mail in it; when a key was passed on; and the
# keys themselves, a stranger's with his address in it.
LEFT_TABLES = ("iroh_gossip_peers", "gossip_timestamp", "public_keys")
LOG_KEEP = 1 << 20          # of bot.log, at each start: a line a message is hundreds of MB in a flooded day
VOLUME_MAX = 2 << 30        # over this it is the machine's own disk, not an image made for the demo
ADDRESS_ONLY = 0x04         # core's DC_GCL_ADDRESS: list the contacts with no key, not those with one

# A message leaves this device this long after it arrives: core's database is
# the one place a stranger's long texts pile up. Over democall.HARD_MAX_S,
# since a call's ring is a message too: deleted while the call is up, the call
# can no longer be ended, and the caller's phone never hears the end.
RETENTION_S = 360
RETENTION_KEY = "delete_device_after"   # core's config key, in seconds
# Core is asked to leave a large file on the relay: nothing here reads a file.
# Best effort: core has its own floor under a small limit, and a refusal is
# only logged (a sweep empties what did land).
DOWNLOAD_LIMIT = 163840
DOWNLOAD_KEY = "download_limit"

# The DC_ names a demo may be started with. Any other DC_ name, and every name
# under the deprecated PIP_CHAT_ prefix, refuses the start.
ALLOWED = frozenset((
    "ROOT", "PROFILE", "AGENT", "NAME", "LOG",          # where it lives and what it is called
    "VOICE", "VOICES_ROOT", "TTS", "TTS_URL", "TTS_MODEL",   # its voice
    "KOKORO_URL", "KOKORO_MODEL", "APPLE_VOICE", "FFMPEG",
    "STT_URL", "STT_MODEL",                             # its hearing
    "STUN_RTO",                                         # the call's consent window
    "GATE",                                             # its one road out (bridge/demoroad.py)
))
PREFIXES = ("DC_", "PIP_CHAT_")
REAL_FILES = ("callers.txt", "channels.txt")    # a real bot's: who may ring it, where it may send
SINGLE = ("Single", 100)    # a 1:1 chat's chat_type: a string on the pinned core, 100 on older ones


def is_demo(profile: str | None) -> bool:
    """Is PROFILE the demo profile? The name, exactly: "Demo" or "demo2" is a
    named profile like any other, gated as the public one is."""
    return profile == NAME


def env_problem(environ: Mapping[str, str] | None = None) -> str | None:
    """A setting the demo does not know is set. -> None, or the refusal,
    naming every such name (never its value)."""
    e = os.environ if environ is None else environ
    bad = []
    for k in sorted(e):
        for p in PREFIXES:
            if k.startswith(p) and (p != "DC_" or k[len(p):] not in ALLOWED):
                bad.append(k)
    if not bad:
        return None
    return (f"the demo profile takes only {', '.join('DC_' + n for n in sorted(ALLOWED))}; "
            f"unset {', '.join(bad)}. It lets any stranger in, so a setting it does not "
            f"know is refused, not ignored.")


def files_problem(root, home) -> str | None:
    """ROOT, or the demo's HOME under it, holds a real bot's callers.txt or
    channels.txt (a link to one counts, dangling or not). -> None, or the
    refusal, naming the file."""
    for d in dict.fromkeys((pathlib.Path(root), pathlib.Path(home))):
        for name in REAL_FILES:
            f = d / name
            if os.path.lexists(f):
                return (f"{f} is a real bot's file, and the demo profile lets any stranger "
                        f"chat and ring. It runs only on a root of its own: set DC_ROOT to a "
                        f"new folder and run `DC_PROFILE={NAME} sessionphone setup` there.")
    return None


def refusal(environ: Mapping[str, str] | None, root, home) -> str | None:
    """Why a demo may not start here: its settings, then its root's files."""
    return env_problem(environ) or files_problem(root, home)


class Replies:
    """May this chat be answered now? allow() counts the answer it allows."""

    def __init__(self, gap: float = REPLY_GAP_S, per_hour: int = REPLY_PER_HOUR,
                 all_per_min: int = REPLY_ALL_PER_MIN,
                 clock: Callable[[], float] = time.monotonic,
                 all_per_hour: int = REPLY_ALL_PER_HOUR) -> None:
        self.gap, self.per_hour, self.all_per_min, self.clock = gap, per_hour, all_per_min, clock
        self.all_per_hour = all_per_hour
        self.chats: dict[int, collections.deque] = {}     # chat id -> its answers, this hour
        self.all: collections.deque = collections.deque()    # every answer, this minute
        self.hour: collections.deque = collections.deque()   # every answer, this hour

    def allow(self, chat_id: int) -> str | None:
        """-> None and the answer is counted, or why this one is not given."""
        now = self.clock()
        while self.all and now - self.all[0] >= 60.0:
            self.all.popleft()
        while self.hour and now - self.hour[0] >= 3600.0:
            self.hour.popleft()
        for cid in [c for c, q in self.chats.items() if not q or now - q[-1] >= 3600.0]:
            del self.chats[cid]         # a chat quiet for an hour is forgotten: the table stays small
        mine = self.chats.get(chat_id)
        while mine and now - mine[0] >= 3600.0:
            mine.popleft()
        if mine and now - mine[-1] < self.gap:
            return f"answered {now - mine[-1]:.0f}s ago (one answer in {self.gap:g}s)"
        if mine and len(mine) >= self.per_hour:
            return f"answered {len(mine)} times this hour (the limit is {self.per_hour})"
        if len(self.all) >= self.all_per_min:
            return f"{len(self.all)} answers went out this minute (the limit is {self.all_per_min})"
        if len(self.hour) >= self.all_per_hour:
            return f"{len(self.hour)} answers went out this hour (the limit is {self.all_per_hour})"
        self.chats.setdefault(chat_id, collections.deque()).append(now)
        self.all.append(now)
        self.hour.append(now)
        return None


class Known:
    """The chats the demo holds, and when each last had a message or a call.
    In memory only: a start deletes whatever a stopped run left (wipe).

    `lock` is held while a message or a ring is handled and while a chat is
    deleted, so a chat is never deleted under a message that is being
    answered, and never answered while it is being deleted. It is held across
    core's RPCs. The table has a short lock of its own (`table`), which is
    never held across one: a call's end (touch, on the loop that carries every
    call's audio) waits on no RPC."""

    def __init__(self, forget: float = FORGET_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.forget, self.clock = forget, clock
        self.last: dict[int, float] = {}
        self.own: set[int] = set()      # core's own chats above LAST_SPECIAL, as a sweep found them
        self.sample: pathlib.Path | None = None     # the sample session's app: make_sample()
        self.shown: set[int] = set()    # the chats it went to
        self.lock = threading.RLock()
        self.table = threading.Lock()

    def touch(self, chat_id: int) -> None:
        """CHAT_ID had a message or a call now."""
        with self.table:
            self.last[int(chat_id)] = self.clock()

    def holds(self, chat_id: int) -> bool:
        with self.table:
            return int(chat_id) in self.last

    def due(self, busy=()) -> list[int]:
        """The chats quiet for `forget` seconds. None of BUSY: a call is up."""
        with self.table:
            now = self.clock()
            return sorted(c for c, t in self.last.items() if now - t >= self.forget and c not in busy)

    def drop(self, chat_id: int) -> None:
        with self.table:
            self.last.pop(int(chat_id), None)
            self.shown.discard(int(chat_id))


def listed(account) -> list[int]:
    """Every chat core lists but its own by number, archived ones too. A
    blocked chat is in neither list. Raises what core raises."""
    chats = list(account.get_chatlist(no_specials=True))
    chats += list(account.get_chatlist(no_specials=True, archived_only=True))
    return sorted({int(c.id) for c in chats if int(c.id) > LAST_SPECIAL})


def is_own(account, chat_id: int) -> bool:
    """Is CHAT_ID core's own above LAST_SPECIAL: its device chat, or the
    account's notes to itself? Raises what core raises."""
    info = account.get_chat_by_id(chat_id).get_basic_snapshot()
    return bool(getattr(info, "is_device_chat", False) or getattr(info, "is_self_talk", False))


def forget_chat(account, chat_id: int) -> str | None:
    """Delete chat CHAT_ID from this device (core deletes its messages on the
    relay too), then each contact in it that is not core's own: a stranger's
    address goes with them. -> None, or why not: the error's kind, never its
    text, which may name an address."""
    try:
        chat = account.get_chat_by_id(chat_id)
        contacts = [c for c in chat.get_contacts() if int(c.id) > LAST_SPECIAL]
        chat.delete()
    except Exception as e:  # noqa: BLE001 - any failure is said, by its kind
        return f"the chat was NOT deleted ({type(e).__name__})"
    left = 0
    for c in contacts:
        try:
            c.delete()
        except Exception:  # noqa: BLE001 - counted, never quoted
            left += 1
    return f"the chat was deleted, {left} of its contacts NOT" if left else None


def see(account, known: Known, log: Callable[[str], None]) -> None:
    """Hand KNOWN every chat core lists that it does not hold. So nothing
    rests on which events core sends: a chat that no message and no ring named
    (core makes one by itself at a join) starts its time at the first sweep
    that lists it; a chat held already keeps its own. Core's own chats are
    noted and left. Under the lock: no message is handled meanwhile, so a chat
    one deletes is not seen after it, and none is touched twice."""
    unread = 0
    with known.lock:
        try:
            chats = listed(account)
        except Exception as e:  # noqa: BLE001 - said by its kind; the next sweep lists again
            log(f"DEMO sweep: core's chats could not be listed ({type(e).__name__})")
            return
        for chat_id in chats:
            if chat_id in known.own or known.holds(chat_id):
                continue
            try:
                own = is_own(account, chat_id)
            except Exception:  # noqa: BLE001 - counted; the next sweep reads it again
                unread += 1
                continue
            if own:
                known.own.add(chat_id)
                continue
            known.touch(chat_id)
            log(f"DEMO chat {chat_id}: in core's list, named by no message or ring so far; "
                f"deleted {known.forget:g}s from now unless one comes")
    if unread:
        log(f"DEMO sweep: {unread} chat(s) in core's list could not be read; the next sweep reads again")


def sweep(account, known: Known, busy: Callable[[], set], log: Callable[[str], None]) -> int:
    """Delete each chat quiet for known.forget seconds, and its contact.
    BUSY() is the chats with a call up: never one of those. -> how many went.
    First every chat core lists is seen (see). A chat that cannot be deleted
    is dropped from KNOWN and said in the log; the next sweep finds it in
    core's list again, so its second try comes known.forget later."""
    see(account, known, log)
    gone = 0
    for chat_id in known.due():
        with known.lock:
            if chat_id not in known.due(busy()):
                continue                # a message or a ring came first
            why = forget_chat(account, chat_id)
            known.drop(chat_id)
        if why:
            log(f"DEMO chat {chat_id}: quiet {known.forget:g}s, but {why}")
        else:
            gone += 1
            log(f"DEMO chat {chat_id}: quiet {known.forget:g}s, deleted with its contact")
    try:
        with known.lock:                # never between a sample's draft and its send (say)
            emptied = empty_blobs(account, log, BLOB_KEEP_S)
        if emptied:
            log(f"DEMO sweep: emptied {emptied} file(s) in core's folder")
    except Exception as e:  # noqa: BLE001 - said by its kind; the next sweep lists again
        log(f"DEMO sweep: core's file folder could not be listed ({type(e).__name__})")
    return gone


def blob_dir(account) -> pathlib.Path:
    """Core's folder of files: each one a message or a profile brought."""
    return pathlib.Path(account._rpc.get_blob_dir(account.id))


def empty_blobs(account, log: Callable[[str], None], older_than: float = 0.0, now: float | None = None) -> int:
    """Empty each file in core's folder last written OLDER_THAN seconds ago
    or more; 0 is every file. Not the account's own picture. Never a link's
    target, nor a folder. -> how many. Raises when the folder cannot be
    listed; files that cannot be emptied are counted in one line, not named,
    since a name may be a stranger's."""
    own = pathlib.PurePath(str(account.get_config("selfavatar") or "")).name
    now = time.time() if now is None else now
    emptied = left = 0
    with os.scandir(blob_dir(account)) as entries:
        for entry in entries:
            try:
                if entry.name == own or not entry.is_file(follow_symlinks=False):
                    continue
                found = entry.stat(follow_symlinks=False)
                if not found.st_size or (older_than and now - found.st_mtime < older_than):
                    continue
                fd = os.open(entry.path, os.O_WRONLY | os.O_NOFOLLOW)
                try:
                    os.ftruncate(fd, 0)
                finally:
                    os.close(fd)
                emptied += 1
            except FileNotFoundError:       # core took it away first
                continue
            except OSError:
                left += 1
    if left:
        log(f"DEMO: {left} file(s) in core's folder could NOT be emptied")
    return emptied


def cut_log(path) -> None:
    """At a start: keep the last LOG_KEEP bytes of the log at PATH, from a
    whole line on. In place, since a full volume has no room for a second file."""
    with contextlib.suppress(FileNotFoundError), open(path, "r+b") as fh:
        size = fh.seek(0, os.SEEK_END)
        if size <= LOG_KEEP:
            return
        fh.seek(size - LOG_KEEP - 1)
        kept = fh.read().partition(b"\n")[2]
        fh.seek(0)
        fh.write(kept)
        fh.truncate()


def core_ended(rpc) -> str | None:
    """How core's own process ended, or None while it runs. A stranger's message
    or audio that breaks core shows here and nowhere else."""
    process = getattr(rpc, "process", None)
    code = process.poll() if process is not None else None
    if code is None:
        return None
    return f"by signal {-code}" if code < 0 else f"with exit {code}"


def room(root) -> tuple[float, int]:
    """ROOT's volume: (the share of it in use, its size in bytes)."""
    v = os.statvfs(root)
    return 1 - v.f_bavail / v.f_blocks, v.f_blocks * v.f_frsize


def volume_problem(root) -> str | None:
    """Why the demo may not run on ROOT's volume, or None. Its size alone:
    how full it is refuses no start, since going online is what frees it."""
    try:
        _, size = room(root)
    except OSError as e:
        return f"the size of the volume its root is on could not be read ({type(e).__name__})"
    if size > VOLUME_MAX:
        return (f"its root is on a volume of {size / (1 << 30):.0f} GB. A stranger can fill what the demo "
                f"writes to: give it an image of its own, {VOLUME_MAX >> 30} GB at most")
    return None


def empty_left(accounts, log: Callable[[str], None]) -> str | None:
    """Before core is started: empty LEFT_TABLES in each database under
    ACCOUNTS, and give the room back to the volume. Core has no call for it,
    so this opens the file, which no core holds: the home's lock is ours. An
    account nobody ever wrote to has no row in any of the three, so core
    misses none. -> None, or why the demo refuses to start. A table core no
    longer has is said: what was in it may be kept elsewhere since."""
    for db in sorted(pathlib.Path(accounts).glob("*/dc.db")):
        try:
            with contextlib.closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=rw", uri=True,
                                                    isolation_level=None)) as conn:
                have = {name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                here = [t for t in LEFT_TABLES if t in have]
                conn.execute("PRAGMA secure_delete=FAST").fetchall()    # else his address stays in a page kept
                conn.execute("BEGIN IMMEDIATE")
                gone = sum(conn.execute(f"DELETE FROM {t}").rowcount for t in here)
                conn.execute("COMMIT")
                conn.execute("PRAGMA incremental_vacuum").fetchall()
        except sqlite3.Error as e:
            return f"could not empty what core keeps of strangers in its database ({type(e).__name__})"
        log(f"DEMO: emptied {gone} row(s) core keeps of strangers when their chats are gone")
        if len(here) < len(LEFT_TABLES):
            log(f"WARNING: DEMO: core has no table {', '.join(t for t in LEFT_TABLES if t not in here)} now: "
                f"what it kept of a stranger's there may be kept elsewhere")
    return None


def everyone(account) -> list[int]:
    """The id of every contact core holds but its own. Core lists them in
    three parts: those with a key, those without (ADDRESS_ONLY), and the
    blocked. While the account's bot flag is off it leaves out each contact it
    only saw in passing (the sender of a join's first step, a group's past
    member): wipe turns the flag on first. Raises what core raises."""
    ids = set()
    for flags in (0, ADDRESS_ONLY):
        ids.update(int(i) for i in account._rpc.get_contact_ids(account.id, flags, None))
    ids.update(int(c.id) for c in account.get_blocked_contacts())
    return sorted(i for i in ids if i > LAST_SPECIAL)


def forget_contact(account, contact_id: int) -> None:
    """Delete contact CONTACT_ID and its 1:1 chat. create_chat finds that
    chat, a blocked one too, which no list names, or makes one: either way it
    is deleted first, since core only hides a contact a chat still holds. A
    failure is not said here: wipe lists again and counts who is left."""
    contact = account.get_contact_by_id(contact_id)
    with contextlib.suppress(Exception):
        contact.create_chat().delete()
    with contextlib.suppress(Exception):
        contact.delete()


def flag_off(account) -> str | None:
    """Turn the account's bot flag off, best effort. -> None, or why it may
    still be on. The flag is in core's database, so it outlives a start
    refused or killed after the wipe turned it on, and no settle follows
    either. Left on, whatever goes online with the account next has core
    accept every contact request by itself, a group's too. So a refused wipe
    calls this (refused), and so do `sessionphone setup` and `link` on
    every root before they go online (account.flag_off_first)."""
    try:
        account.set_config("bot", "0")
        if str(account.get_config("bot") or "").strip() == "1":
            return "core did not keep bot=0"
    except Exception as e:  # noqa: BLE001 - said by its kind; the wipe's refusal stands either way
        return type(e).__name__
    return None


def wipe(account, log: Callable[[str], None]) -> str | None:
    """Before start_io(): delete every chat and every contact a stopped run
    left, so nothing of a stranger outlives the process that held its limits.
    Core's own chats (device, saved messages) stay. -> None, or why the demo
    refuses to start: what is there could not be listed.

    Two passes: the chats core lists, each with its contacts; then every
    contact core still holds (everyone), each with its 1:1 chat. Then every
    file but the account's own picture is emptied. The second pass
    turns the account's bot flag ON and leaves it on: settle runs next, before
    start_io(), and turns it off or refuses the start. Every refusal here
    goes one way out (refused), which turns the flag off: no settle follows a
    refusal, and the flag may be on from a run that stopped before its own."""
    try:
        chats = listed(account)
    except Exception as e:  # noqa: BLE001 - any failure refuses the start
        return refused(account, f"could not list the chats a stopped run left ({type(e).__name__})")
    gone = kept = 0
    for chat_id in chats:
        try:
            if is_own(account, chat_id):
                continue
        except Exception:  # noqa: BLE001 - counted below
            kept += 1
            continue
        if forget_chat(account, chat_id) is None:
            gone += 1
        else:
            kept += 1
    why = None
    try:
        account.set_config("bot", "1")
        if str(account.get_config("bot") or "").strip() != "1":
            why = "core did not keep bot=1 for the listing"
        else:
            contacts = everyone(account)
            for contact_id in contacts:
                forget_contact(account, contact_id)
            left = everyone(account)    # the judge: who core still holds
    except Exception as e:  # noqa: BLE001
        why = type(e).__name__
    if why:
        return refused(account, f"could not list the contacts a stopped run left ({why})")
    try:
        emptied = empty_blobs(account, log)
    except Exception as e:  # noqa: BLE001 - any failure refuses the start
        return refused(account, f"could not list the files a stopped run left ({type(e).__name__})")
    log(f"DEMO: deleted {gone} chat(s) and {len(contacts) - len(set(left) & set(contacts))} more "
        f"contact(s) a stopped run left, and emptied {emptied} file(s)"
        + (f"; {kept} chat(s) and {len(left)} contact(s) could NOT be deleted" if kept or left else ""))
    return None


def refused(account, why: str) -> str:
    """A wipe's refusal, its one way out: the account's bot flag is turned off
    first (flag_off). -> WHY, and when the flag may still be on, that too."""
    still = flag_off(account)
    return why + (f"; the account's bot flag may still be on ({still}): run no `setup` or `link` "
                  f"on this root before a start that passes" if still else "")


def settle(account, log: Callable[[str], None]) -> str | None:
    """The account's own switches, before start_io(). -> None, or why the
    demo refuses to start.

    The core's bot flag goes off: with it on the core accepts every contact
    request by itself, a group's too, and this module accepts 1:1 chats only.
    Every start finds it on, since wipe turned it on to list the contacts.
    The messages' six minutes are set. Either failing refuses the start. The download
    limit is best effort."""
    try:
        if str(account.get_config("bot") or "").strip() == "1":
            account.set_config("bot", "0")
            if str(account.get_config("bot") or "").strip() == "1":
                return "core did not keep bot=0: the account's bot flag is still on"
            log("DEMO: turned the account's bot flag off: a chat is accepted here, 1:1 only")
    except Exception as e:  # noqa: BLE001 - any failure refuses the start
        return f"could not turn the account's bot flag off ({type(e).__name__}: {e})"
    try:
        account.set_config(RETENTION_KEY, str(RETENTION_S))
        if str(account.get_config(RETENTION_KEY) or "").strip() != str(RETENTION_S):
            return (f"core did not keep {RETENTION_KEY}={RETENTION_S}: "
                    f"it says {account.get_config(RETENTION_KEY)!r}")
    except Exception as e:  # noqa: BLE001
        return f"could not set {RETENTION_KEY}={RETENTION_S} ({type(e).__name__}: {e})"
    log(f"DEMO: messages leave this device {RETENTION_S / 60:g} min after they arrive "
        f"({RETENTION_KEY}={RETENTION_S})")
    try:
        account.set_config(DOWNLOAD_KEY, str(DOWNLOAD_LIMIT))
    except Exception as e:  # noqa: BLE001 - best effort
        log(f"DEMO: core's {DOWNLOAD_KEY} not set ({type(e).__name__}: {e}); no file is read either way")
    try:
        account.set_config(STATUS_KEY, STATUS)
    except Exception as e:  # noqa: BLE001 - best effort: with no mark the chat has two tabs fewer
        log(f"DEMO: core's {STATUS_KEY} not set ({type(e).__name__}): no app shows it as an agent")
    return None


def make_sample(home, log: Callable[[str], None]) -> pathlib.Path | None:
    """At a start: the sample session's app, built from the page that ships,
    into the demo's folder HOME. -> its path, or None: the texts go alone then."""
    try:
        from sessionphone.view import follower
        return pathlib.Path(follower.build_app(str(pathlib.Path(home) / SAMPLE_FILE), SAMPLE_TITLE))
    except Exception as e:  # noqa: BLE001 - said by its kind; the demo does without
        log(f"DEMO: the sample session was not built ({type(e).__name__}): the texts go alone")
        return None


def say(account, chat, chat_id: int, text: str, known: Known, log: Callable[[str], None]) -> str:
    """Send CHAT the fixed TEXT. The first one a chat gets carries the sample
    session, the app and its update: a draft with both, sent as one message, since
    an update sent after it is a second mail, which core may hold back. The
    chat is marked only after a send that worked. When the app cannot go, the
    text goes alone. Under known.lock. -> what went, in words for the log."""
    if known.sample is None or chat_id in known.shown:
        chat.send_text(text)
        return "the fixed text"
    try:
        chat.set_draft(text=text + SAMPLE, file=str(known.sample), filename=SAMPLE_FILE, viewtype="Webxdc")
        chat.get_draft().message.send_webxdc_status_update({"payload": SESSION}, SAMPLE_TITLE)
        account._rpc.misc_send_draft(account.id, chat_id)
    except Exception as e:  # noqa: BLE001 - said by its kind, never its text
        with contextlib.suppress(Exception):
            chat.remove_draft()
        log(f"DEMO chat {chat_id}: the sample session was not sent ({type(e).__name__})")
        chat.send_text(text)
        return "the fixed text"
    known.shown.add(chat_id)
    return "the fixed text and the sample session"


def road(account) -> str | None:
    """Before start_io(): the gate is there and is ours, and core's every
    connection goes by it. -> None, or why the demo refuses to start."""
    try:
        demoroad.first(account)
    except demoroad.NoRoad as e:
        return str(e)
    return None


class Ring(NamedTuple):
    """A ring as core's INCOMING_CALL carries it, for one that came without."""
    chat_id: int
    msg_id: int
    place_call_info: str
    has_video: bool


def _is_call(snap) -> bool:
    """A call's own message (its ring): answered by the call, never by REPLY."""
    return str(getattr(snap, "view_type", "") or "").rsplit(".", 1)[-1].lower() == "call"


def is_single(info) -> bool:
    """A 1:1 chat. Anything else (a group, a broadcast, a mailing list, a chat
    whose kind cannot be read) is not."""
    kind = getattr(info, "chat_type", None)
    return kind in SINGLE or getattr(kind, "value", None) in SINGLE


def on_message(account, event, replies: Replies, log: Callable[[str], None], known: Known) -> str:
    """One incoming message. -> what was done with it, one word (the tests
    read it): "answered", or why it was not. The message's text is never read."""
    with known.lock:
        return _on_message(account, event, replies, log, known)


def _on_message(account, event, replies: Replies, log: Callable[[str], None], known: Known) -> str:
    chat_id, msg_id = int(event.chat_id), int(event.msg_id)
    msg = account.get_message_by_id(msg_id)
    chat = account.get_chat_by_id(chat_id)
    info = chat.get_basic_snapshot()
    if getattr(info, "is_device_chat", False) or getattr(info, "is_self_talk", False):
        return "own"                    # the core's notices, the account's notes to itself
    if not is_single(info):
        # never accepted and never answered, so it cannot be made to post into
        # a room; deleted at once, its members' contacts too, so nothing of it stays
        account.mark_seen_messages([msg])
        why = forget_chat(account, chat_id)
        known.drop(chat_id)
        log(f"DEMO msg {msg_id} in chat {chat_id}: not a 1:1 chat, not accepted, not answered; "
            + (why or "the chat and its contacts deleted"))
        return "group"
    request = bool(getattr(info, "is_contact_request", False))
    snap = msg.get_snapshot()
    if getattr(snap, "is_info", False) or _is_call(snap):
        account.mark_seen_messages([msg])
        known.touch(chat_id)            # kept for now, so the sweep deletes it in its turn
        return "notice"                 # the core's own line, or a call's ring: nothing to answer
    if not getattr(snap, "show_padlock", False):
        # not encrypted: its sender is whoever the mail says, so nothing goes
        # back, not a reply and not a read receipt (it is not marked seen)
        if request:                     # never taken: it holds no limit, so it goes at once
            why = forget_chat(account, chat_id)
            known.drop(chat_id)
            log(f"DEMO msg {msg_id} in chat {chat_id}: not encrypted, not accepted, not answered; "
                + (why or "the chat and its contact deleted"))
        else:
            log(f"DEMO msg {msg_id} in chat {chat_id}: not encrypted, not answered")
        return "plain"
    known.touch(chat_id)
    if request:
        chat.accept()
        log(f"DEMO chat {chat_id}: accepted (anyone may chat with the demo)")
    account.mark_seen_messages([msg])
    if getattr(snap, "is_bot", False):
        log(f"DEMO msg {msg_id} in chat {chat_id}: from a bot, not answered")
        return "bot"
    why = replies.allow(chat_id)
    if why:
        log(f"DEMO msg {msg_id} in chat {chat_id}: not answered, {why}")
        return "limited"
    sent = say(account, chat, chat_id, REPLY, known, log)
    log(f"DEMO msg {msg_id} in chat {chat_id}: answered with {sent}")
    return "answered"


def on_change(account, event, manager, replies: Replies, log: Callable[[str], None], known: Known) -> str:
    """Core says only MSGS_CHANGED of a ring in a chat that is still a request,
    and of every message after it: no INCOMING_CALL, no INCOMING_MSG (core
    2.69.0). Such a chat is anyone's who joined once and was forgotten since
    (sweep, or a start's wipe), and rings before writing. So a request's ring
    is taken here as any ring, and its text as any text. Everything else that
    changed is left. -> what was done, one word (the tests read it)."""
    chat_id, msg_id = int(getattr(event, "chat_id", 0) or 0), int(getattr(event, "msg_id", 0) or 0)
    if chat_id <= 0 or msg_id <= 0:
        return "none"                   # "something changed", with no message named
    with known.lock:
        try:
            info = account.get_chat_by_id(chat_id).get_basic_snapshot()
            if not getattr(info, "is_contact_request", False):
                return "none"
            msg = account.get_message_by_id(msg_id)
            call = msg.get_call_info() if _is_call(msg.get_snapshot()) else None
        except Exception as e:  # noqa: BLE001 - deleted since, or not readable: nothing to answer
            log(f"DEMO msg {msg_id} in chat {chat_id}: a request's, not read ({type(e).__name__})")
            return "unread"
        if call is None:                # outside the try: a send that fails is no reading that failed
            return _on_message(account, event, replies, log, known)
        known.touch(chat_id)
        if getattr(getattr(call, "state", None), "kind", None) != "Alerting":
            return "over"               # it rings no more: a text, or the next ring, finds the demo
        if manager is None:
            log(f"DEMO call msg {msg_id}: not answered, no media pack")
            return "no media"
        manager.incoming(account, Ring(chat_id, msg_id, call.sdp_offer, bool(call.has_video)))
        return "ring"


def on_join(account, event, welcomes: Replies, log: Callable[[str], None], known: Known) -> str:
    """Somebody has joined by the invite link: core says so once the join is
    whole, and his key is known by then. He is told what this is and what to
    press, once an hour at most, however often he joins. -> one word."""
    chat_id = int(getattr(event, "chat_id", 0) or 0)
    if chat_id <= LAST_SPECIAL or getattr(event, "progress", 0) != 1000:
        return "none"                   # not whole, or core names no chat of his
    with known.lock:
        chat = account.get_chat_by_id(chat_id)
        if not is_single(chat.get_basic_snapshot()):
            return "group"
        known.touch(chat_id)
        why = welcomes.allow(chat_id)
        if why:
            log(f"DEMO chat {chat_id}: joined, not welcomed, {why}")
            return "limited"
        sent = say(account, chat, chat_id, WELCOME, known, log)
        log(f"DEMO chat {chat_id}: joined, welcomed with {sent}")
        return "welcomed"


def handle_events(account, manager, replies: Replies, log: Callable[[str], None], kinds,
                  known: Known) -> None:
    """The demo's whole event loop: a message, a call's ring and its end, a
    join, and what a request brings (on_change). Every other event (a reaction,
    a webxdc tap or datum) is dropped unread. MANAGER is democall's, or None with no media pack: a
    call is then logged and left to ring out. KINDS is the rpc client's
    EventType."""
    welcomes = Replies(gap=0.0, per_hour=1, all_per_min=WELCOME_ALL_PER_MIN,
                       all_per_hour=WELCOME_ALL_PER_HOUR, clock=replies.clock)
    while True:
        event = account.wait_for_event()
        kind = getattr(event, "kind", None)
        try:
            if kind == kinds.INCOMING_MSG:
                on_message(account, event, replies, log, known)
            elif kind == kinds.INCOMING_CALL:
                if manager is None:
                    log(f"DEMO call msg {getattr(event, 'msg_id', '?')}: not answered, no media pack")
                else:
                    manager.incoming(account, event)
            elif kind == kinds.SECUREJOIN_INVITER_PROGRESS:
                on_join(account, event, welcomes, log, known)
            elif kind == kinds.MSGS_CHANGED:
                on_change(account, event, manager, replies, log, known)
            elif kind == kinds.CALL_ENDED and manager is not None:
                manager.ended(event.msg_id)
        except Exception:  # noqa: BLE001 - one event that fails ends no loop; it is logged whole
            log(f"DEMO {kind} handler failed:\n" + traceback.format_exc())


STOP_BACKSTOP_S = 6.0


def stop_on_sigterm(manager, log: Callable[[str], None]) -> None:
    """SIGTERM ends each live call (the phone hangs up too), then exits
    128+15. A backstop ends the process if a call will not close."""
    stopping = []

    def on_sigterm(signum, frame):
        if stopping:
            return
        stopping.append(signum)
        code = 128 + signum
        budget = getattr(manager, "stop_s", 0.0) if manager is not None else 0.0
        t = threading.Timer(budget + STOP_BACKSTOP_S, os._exit, args=(code,))
        t.daemon = True
        t.start()
        try:
            log("SIGTERM: stopping")
            if manager is not None:
                manager.stop("the demo was stopped (SIGTERM)")
        except Exception:  # noqa: BLE001 - it exits either way; it is logged whole
            log("SIGTERM: stopping the calls failed:\n" + traceback.format_exc())
        sys.exit(code)
    try:
        signal.signal(signal.SIGTERM, on_sigterm)
    except ValueError as e:     # not the main thread (a test)
        log(f"SIGTERM handler not installed: {e}")


def more_files() -> int:
    """Let this process, and the core it starts, hold FILES_MAX files at once,
    or as many as the host allows; the number it may hold now. macOS starts a
    process with 256, and a call holds about four: past 60 calls (24 Dec 2026)
    the log could not be opened, the process ended, and every call with it."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    most = FILES_MAX if hard == resource.RLIM_INFINITY else min(FILES_MAX, hard)
    if soft != resource.RLIM_INFINITY and soft < most:
        resource.setrlimit(resource.RLIMIT_NOFILE, (most, hard))
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def named(account, home: pathlib.Path, log: Callable[[str], None]) -> None:
    """Before start_io(): the account is called SHOWN, and the invite saved in
    HOME ends in that name. Core puts a new s= in the invite it writes, and
    still takes the old one (tried on 2.69.0): links given out keep working.
    A name that cannot be set stops no start."""
    try:
        said = displayname.at_start(account, home, NAME, SHOWN)
    except Exception as e:  # noqa: BLE001 - said by its kind, as every failure of core's here
        said = f"name: not changed ({type(e).__name__})"
    if said:
        log(f"DEMO {said}")


def _refuse(bot, why: str) -> None:
    """Say WHY on stderr and in bot.log, then exit 2 (as the bot's own start does)."""
    why = f"REFUSED to start: {why}"
    print(f"sessionphone bot ({NAME}): {why}", file=sys.stderr)
    try:
        with bot.log_open() as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {why}\n")
    except OSError:
        pass                    # stderr has it: launchd keeps that too
    sys.exit(2)


def main(bot) -> None:
    """The demo's start, in place of bot.main(). BOT is the bot module that
    was asked to run (it is __main__ under launchd, so it is handed in, never
    imported a second time): its log, its root and lock checks, its
    transcribe, its watchdog. Nothing of its mail, outbox, sweep or gate."""
    dc_env, log = bot.dc_env, bot.log
    why = (refusal(os.environ, dc_env.ROOT, dc_env.home_dir())
           or bot.check_root() or volume_problem(dc_env.ROOT) or bot.check_stt() or bot.take_home_lock())
    if why:
        _refuse(bot, why)
    try:
        cut_log(bot.LOG)
    except OSError as e:
        log(f"DEMO: bot.log could not be cut ({type(e).__name__})")
    log(f"DEMO: {more_files()} files at once")
    log(f"DEMO profile on {dc_env.home_dir()}: any stranger may chat and ring. No seat: "
        f"nothing is mailed, no outbox is read, no file is read. Replies: the fixed text, "
        f"with a sample session once a chat, and on a call a greeting and an echo.")
    why = empty_left(dc_env.home_dir() / "accounts", log)     # never DC_ACCOUNTS: it is not in ALLOWED
    if why:
        _refuse(bot, why)
    path, where, version = bot.server_choice()
    log(f"rpc server: {path} ({where}, deltachat-rpc-server {version})")
    with bot.Rpc(accounts_dir=str(bot.ACCOUNTS), rpc_server_path=path) as rpc:
        found = bot.DeltaChat(rpc).get_all_accounts()
        if not found or not found[0].is_configured():
            _refuse(bot, f"no configured account in {bot.ACCOUNTS} - run "
                         f"`DC_PROFILE={NAME} sessionphone setup` on this root first")
        account = found[0]
        why = wipe(account, log) or settle(account, log) or road(account)
        if why:
            _refuse(bot, why)
        named(account, dc_env.home_dir(), log)
        known = Known()
        known.sample = make_sample(dc_env.home_dir(), log)
        manager = None
        if bot.CALLS_MISSING or bot.calls is None:
            log(f"DEMO CALLS REFUSED: {bot.media.calls_refused(bot.CALLS_MISSING)}")
        else:
            from sessionphone.bridge import democall  # the media pack: only now
            manager = democall.arm(log, bot.transcribe, known,
                                   demoroad.Turn(account, demoroad.gate_of(), log))
        stop_on_sigterm(manager, log)
        account.start_io()
        log(f"online as {account.get_config('displayname') or NAME} "
            f"<{bot.address(account) or '(no address)'}> - listening (profile {NAME})")
        replies = Replies()
        t = threading.Thread(target=handle_events, name="demo-events", daemon=True,
                             args=(account, manager, replies, log, bot.EventType, known))
        t.start()
        dog = bot.Watchdog(account)     # offline too long: exit non-zero, launchd restarts it

        def busy() -> set:
            return {s.chat_id for s in list(manager.sessions.values())} if manager is not None else set()
        born = swept = looked = time.monotonic()
        tight = False
        while True:
            how = core_ended(rpc)
            if how:                         # nothing but a start brings it back: the watchdog would wait five minutes
                log(f"FATAL: DEMO: core's process ended {how}: exiting 1, a call up or not")
                sys.exit(1)
            bot.alive_or_exit(t, dog)
            now = time.monotonic()
            if now - born >= FULL_FROM_S and now - looked >= FULL_LOOK_S:
                was, looked = tight, now
                share, _ = room(dc_env.ROOT)
                tight = share >= FULL
                if tight and was:
                    log(f"DEMO: its volume is {100 * share:.0f} percent full: exiting {FULL_EXIT}, a call up or "
                        f"not. The start that follows deletes all of it, which needs this much room free")
                    sys.exit(FULL_EXIT)
            if time.monotonic() - born >= RESTART_S and not busy():
                log(f"DEMO: up {RESTART_S / 3600:g} h and no call is up: exiting {RESTART_EXIT}, so "
                    f"launchd starts it again and the start deletes what no sweep can list")
                sys.exit(RESTART_EXIT)
            if time.monotonic() - swept >= SWEEP_S:
                swept = time.monotonic()
                try:
                    sweep(account, known, busy, log)
                except Exception as e:  # noqa: BLE001 - said by its kind; the next sweep tries again
                    log(f"DEMO sweep failed ({type(e).__name__})")
            time.sleep(1)
