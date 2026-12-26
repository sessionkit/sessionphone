"""democall.py - the demo profile's calls: a greeting, then an echo.

Any 1:1 chat may ring the demo (bridge/demo.py says what the demo is and why
it holds no seat). A call is the bridge's own CallSession, so the wire is the
one every bot's calls use, with each way out to a seat closed here:

  mail        _hooks.mail_in is REFUSED (refuse_mail): any path of the base
              class that mails, one written after this file too, sends
              nothing. The turn, the ring, the missed call, the mute line, the
              preview and the transcript are overridden to do nothing first.
  the legs    DemoManager.start() starts none: no mail leg reads a box into
              the call, no mouth socket speaks into it, no ear socket hands
              its audio to a listener.
  the record  recording is fixed off, with no notice; the heard log is the
              null sink; no call-live.json names the call; the transcript is
              not written; the call's folder (its SDP, its chunks) is removed
              at hang-up, and every folder left by a stopped run at start.
  the chat    nothing is posted into the chat from a call: no drop line, no
              barge-in remainder, no words TTS could not say.

WHERE A CALLER'S AUDIO GOES. The VAD cuts it into chunks, each one wav in the
call's folder until speech-to-text returns; the text of a turn, cut to
ECHO_MAX characters, goes to the TTS server as "I heard: ..." and back into
the same call. Nowhere else. bot.log gets a count of the characters, never
the words (quiet(): best effort, by the line's first word).

LIMITS. CALLS_MAX calls at once and one per chat; a chat has CALLS_PER_CHAT
calls answered in CALL_WINDOW_S, and all chats together CALLS_PER_HOUR an
hour: the speech-to-text behind a call is the fleet's, and it is not a
stranger's for the asking. A ring that is not encrypted is not answered. A
call past a limit is not answered, and its caller is told so: one fixed line
in the chat, with when to ring again, and the ring is ended, so the phone
stops (tell()). The lines have a limit of their own, TELL_*: past it a ring
is left to ring out. A call the relay gives no address, asked twice (twice()),
is ended with a line of the same kind. A ring whose offer asks too much
(bridge/demooffer.py) is not answered, and is told the same. A call ends
CALL_MAX_S after it connects, with GOODBYE. A session that has not ended
HARD_MAX_S after it rang is ended and forgotten, so no stuck call can hold a
place for good. An echo is not said while more than BACKLOG_MAX_S of speech is
still queued.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import math
import re
import shutil
import time
import traceback
from collections.abc import Callable

from aioice import stun
from aioice import turn as aioice_turn

from sessionphone.bridge import calls, demo, demooffer, demoroad, recording
from sessionphone.bridge.heard_sink import NullSink

GREETING = ("Hi, this is the VoiceMode demo. Say something, and I will say it back. "
            "This call ends after three minutes.")
GOODBYE = "That is the three minute demo. Thanks for calling. Goodbye."
ECHO = "I heard: {}"
ECHO_MAX = 200              # characters of a turn said back
CALL_MAX_S = 180.0          # a connected call's length
CALLS_MAX = 30              # calls held at once, ringing ones too
# The fleet's speech servers answer a demo call. One chat: the first call and
# one redial in ten minutes (a stricter one call would leave a caller whose
# first try failed with no answer). All chats: 600 an hour, which is CALLS_MAX
# lines with a call of CALL_MAX_S on each for the whole of it: so the lines are
# what turns a caller away, and he is told to ring again in minutes.
# Thirty, from a trial with no limit (24 Dec 2026, an M4 Max): 44 calls at
# once were all answered and heard, but this process's work grew from one core
# at 30 to three at 43. And thirty is ten new callers a minute, which one
# account's mail can carry: about 60 a minute, five for each new caller.
CALL_WINDOW_S = 600.0       # a chat's answered calls are counted over this long
CALLS_PER_CHAT = 2          # calls a chat has answered in CALL_WINDOW_S
CALLS_PER_HOUR = 600        # calls answered in an hour, over all chats
# What a caller past a limit reads in the chat. {} is a time, as minutes().
FULL = "All my lines are busy just now. Please ring me again in a few minutes."
STILL_UP = "Your last call is still open on my side. Please ring me again in a few minutes."
YOUR_TURN_IS_OVER = ("You have had {} calls, and others want to ring too. "
                     "Please ring me again in {}.")
HOUR_FULL = "I have taken all the calls I can for now. Please ring me again in {}."
# And one whose call got no address of the relay's (demoroad.NoRoad), asked twice.
NO_LINE = "I could not get a line for your call. Please ring me again."
# Each line told is three mails: the line, the ring's end, and core's receipt
# for the ring. demo.Replies counts these apart from the chat's own answers: a
# caller who has just been answered in the chat is still told. A caller past
# these is told nothing, and his ring rings out: so all chats together have
# what the account's mail carries, 60 a minute. At ten a minute, 11 of 30
# callers past the lines were told nothing (24 Dec 2026: one more each 2.5 s).
TELL_PER_HOUR = 6           # lines one chat is told in an hour
TELL_ALL_PER_MIN = 20       # and all chats together in a minute
TELL_ALL_PER_HOUR = 600     # and in an hour
BACKLOG_MAX_S = 8.0         # no echo is added behind more queued speech than this
GOODBYE_WAIT_S = 8.0        # the goodbye's render and playout, at most
HARD_MAX_S = CALL_MAX_S + 150.0     # from the ring: core rings 120 s, then the call
END_CALL_WAIT_S = 10.0      # the core's end_call, at most

# calls.py's switches a demo never leaves to a default or a setting. arm()
# sets each one, in this process only (a demo's process runs nothing else).
FORCED = {
    "RING": False,                  # no seat to ring: a call is answered at once
    "EARS": False,                  # the energy-VAD path; no in-process ears leg
    "PREVIEWS": False,              # no preview mail
    "BARGE_IN_KEEP_TEXT": False,    # a cut line's rest is not posted into the chat
    "FIRST_CALL_WAIT": False,       # no wait music, no macOS say
    "NOBODY_LINE": False,           # it has no agent, and says so itself
    "NO_REPLY_S": 0.0,              # no holding line: nothing is waited for
    "POST_TRANSCRIPT": False,       # no transcript into the chat
}

# A calls.py log line that carries words (the caller's, or the echo of them)
# starts with one of these. quiet() keeps its head and counts the rest.
WORDY = ("HEARD ", "heard ", "TURN ", "SPOKE ", "ECHO ", "NOISE ", "BARGE-IN ", "PREVIEW ")
_TAG = re.compile(r" \[call \d+\]$")


def log(msg: str) -> None:
    calls.log(msg)


def quiet(write: Callable[[str], None]) -> Callable[[str], None]:
    """WRITE, for a demo's calls: a line that would carry what was said keeps
    its head, up to the first ": ", and says how many characters followed."""
    def out(line: str) -> None:
        body = line[5:] if line.startswith("CALL ") else line
        if body.startswith(WORDY):
            head, sep, rest = line.partition(": ")
            m = _TAG.search(rest)
            tag = m.group(0) if m else ""
            rest = rest[:m.start()] if m else rest
            line = f"{head}{sep}[{len(rest)} characters not logged]{tag}" if sep else head
        write(line)
    return out


def refuse_mail(*args, **kw) -> bool:
    """calls._hooks.mail_in under the demo: nothing is sent, and it says so.
    Never what the mail was: its subject and body may carry a caller's words."""
    log("DEMO: a mail to a seat was asked for and REFUSED: the demo mails nothing")
    return False


def minutes(seconds: float) -> str:
    """A wait as a caller reads it, never shorter than it is."""
    n = max(1, math.ceil(seconds / 60.0))
    return "a minute" if n == 1 else f"{n} minutes"


def echo_line(text: str) -> str:
    """What is said back for one turn: ECHO around its first ECHO_MAX
    characters, cut at a word's end when it is longer."""
    said = " ".join(str(text or "").split())
    if len(said) > ECHO_MAX:
        said = said[:ECHO_MAX + 1].rsplit(" ", 1)[0][:ECHO_MAX].rstrip(" ,;:") + " ..."
    return ECHO.format(said)


class DemoSession(calls.CallSession):
    """One demo call: greeted, echoed, ended at CALL_MAX_S. Nothing leaves it
    but speech into the same call."""

    limit_task = None       # the CALL_MAX_S timer, from connect
    reap = None             # the manager's HARD_MAX_S handle, from the ring
    addresses_told = 0      # addresses that came over the data channel

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.heard = NullSink()         # never VoiceMode's heard log, whatever DC_HEARD says
        self.rec_state = None

    # ---- who is calling is never read

    async def _names(self):
        self.chat_name, self.caller = "demo", "caller"

    # ---- nothing is mailed, kept or posted

    def _mail_missed(self, why, took):
        pass

    def _mail_ringing(self):
        pass

    def _on_muted(self, data):
        pass        # the caller's own bytes: not parsed, not logged

    def _mail_muted(self, now_muted):
        pass

    def _no_sound(self, now):
        pass        # no agent to tell, and no line in the log

    def _sound(self, now):
        pass

    async def _preview_out(self, p):
        pass

    def _live_write(self):
        pass

    def _live_clear(self):
        return False

    def _drop_line_post(self, closed_at):
        pass

    def _rec_notice_post(self):
        pass

    async def _rec_notice_speak(self):
        pass

    def _rec_end(self):
        pass        # the whole folder goes in close()

    def transcript_out(self):
        pass

    # ---- its road: the gate, and the relay's address alone (bridge/demoroad.py)

    def _ice_servers(self):
        turn = self.manager.turn
        if turn is None:
            raise demoroad.NoRoad("no gate")
        return turn.servers()

    def _offer_in(self, sdp):
        return demooffer.taken(sdp)

    def _answer_out(self, sdp):
        return demoroad.relayed_only(sdp)

    async def _add_candidate(self, data):
        """An address over the data channel: read TOLD_MAX times, then no more."""
        self.addresses_told += 1
        if self.addresses_told <= demooffer.TOLD_MAX:
            await super()._add_candidate(data)
        elif self.addresses_told == demooffer.TOLD_MAX + 1:
            log(f"DEMO call msg {self.msg_id}: more than {demooffer.TOLD_MAX} addresses "
                f"over its data channel, no more are read")

    # ---- the call

    async def _open(self):
        """The call is up: the limit starts, then the greeting. No chat line,
        no mail, no notice, no live file."""
        self.started = time.time()
        self.limit_task = asyncio.ensure_future(self._limit())
        log(f"DEMO call msg {self.msg_id} in chat {self.chat_id}: connected; "
            f"it ends in {CALL_MAX_S:g}s")
        await self.speak(GREETING, fallback=False, opening=True)

    async def _mail_turn(self, text, detector=None):
        """A turn is said back, never mailed."""
        text = calls.flat(text)
        self._turn_times()
        if not text or calls.no_real_word(text) or self.closed:
            return
        self.turn_n += 1
        voice = self.voice
        queued = voice.queued_s()
        if queued > BACKLOG_MAX_S or len(voice.waiting) > 1:
            log(f"DEMO turn {self.turn_n}: not said back, {queued:.0f}s of speech "
                f"and {len(voice.waiting)} line(s) are still queued")
            return
        log(f"DEMO turn {self.turn_n}: said back ({len(text)} characters heard)")
        await self.speak(echo_line(text), fallback=False, floor=True)

    async def _limit(self):
        try:
            await asyncio.sleep(CALL_MAX_S)
        except asyncio.CancelledError:
            return
        log(f"DEMO call msg {self.msg_id}: {CALL_MAX_S:g}s reached, ending it")
        try:
            await asyncio.wait_for(self._goodbye(), GOODBYE_WAIT_S)
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 - a goodbye that fails or is slow never keeps the call
            pass
        await self.manager.end(self, "the demo's time limit")

    async def _goodbye(self):
        self.voice.drop()               # whatever was queued gives way to the goodbye
        await self.speak(GOODBYE, fallback=False)
        await asyncio.sleep(self.voice.queued_s() + 0.3)

    async def close(self, why, by_bot=False):
        task, self.limit_task = self.limit_task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        try:
            await super().close(why, by_bot=by_bot)
        finally:
            # forgotten whatever the base did: close() returns early for a call
            # with no peer connection yet, and that call would hold its place
            self.manager.forget(self)
            shutil.rmtree(self.dir, ignore_errors=True)     # its SDP, any chunk left


class DemoManager(calls.CallManager):
    """The demo's calls. start() starts the loop and none of the legs."""

    stop_s = calls.STOP_S
    clock = staticmethod(time.monotonic)
    known = None            # demo.Known, from arm(): the chats the demo holds for now
    turn = None             # demoroad.Turn, from arm(): the relay's TURN login, by the gate

    def __init__(self):
        super().__init__()
        self.hour = collections.deque()     # when each call of this hour was answered
        self.rings = {}                     # chat id -> when its calls of this window were answered
        self.told = demo.Replies(gap=0.0, per_hour=TELL_PER_HOUR, all_per_min=TELL_ALL_PER_MIN,
                                 all_per_hour=TELL_ALL_PER_HOUR, clock=lambda: self.clock())

    def start(self):
        self.thread.start()
        log(f"DEMO calls: any 1:1 chat may ring; {CALLS_MAX} at once, one a chat, "
            f"{CALLS_PER_CHAT} a chat in {CALL_WINDOW_S:g}s, {CALLS_PER_HOUR} an hour, "
            f"{CALL_MAX_S:g}s each; no mail leg, no mouth leg, no ear leg, no recording")

    def limit(self, chat_id):
        """The limit this ring is past, as (why, what its caller is told), or None."""
        held = list(self.sessions.values())
        if len(held) >= CALLS_MAX:
            return f"{len(held)} calls are up (the limit is {CALLS_MAX})", FULL
        # a call the caller has hung up is closing, and no reason to refuse his redial
        if any(s.chat_id == chat_id and not s.remote_ended for s in held):
            return "this chat has a call up already", STILL_UP
        now = self.clock()
        while self.hour and now - self.hour[0] >= 3600.0:
            self.hour.popleft()
        for cid in [c for c, q in self.rings.items() if not q or now - q[-1] >= CALL_WINDOW_S]:
            del self.rings[cid]             # the table stays small
        mine = self.rings.get(chat_id)
        while mine and now - mine[0] >= CALL_WINDOW_S:
            mine.popleft()
        if mine and len(mine) >= CALLS_PER_CHAT:
            return (f"this chat had {len(mine)} calls answered in the last {CALL_WINDOW_S:g}s "
                    f"(the limit is {CALLS_PER_CHAT})",
                    YOUR_TURN_IS_OVER.format(len(mine), minutes(CALL_WINDOW_S - (now - mine[0]))))
        if len(self.hour) >= CALLS_PER_HOUR:
            return (f"{len(self.hour)} calls were answered this hour (the limit is {CALLS_PER_HOUR})",
                    HOUR_FULL.format(minutes(3600.0 - (now - self.hour[0]))))
        return None

    def refusal(self, account, chat_id, msg_id):
        """Why this ring is neither answered nor told anything, or None. A chat
        that is still a request is accepted here, as a message from it would be."""
        try:
            chat = account.get_chat_by_id(chat_id)
            info = chat.get_basic_snapshot()
            if not demo.is_single(info):
                return "not a 1:1 chat"
            # the ring is a message: answered only when it came encrypted
            if not getattr(account.get_message_by_id(msg_id).get_snapshot(), "show_padlock", False):
                return "its ring was not encrypted"
            if getattr(info, "is_contact_request", False):
                chat.accept()
                log(f"DEMO chat {chat_id}: accepted (anyone may ring the demo)")
        except Exception as e:  # noqa: BLE001 - a chat that cannot be read is not answered
            return f"could not read the chat ({type(e).__name__})"
        return None

    def say(self, account, chat_id, msg_id, line):
        """LINE to the caller, in the chat. A bot is told nothing: two of them
        would ring each other for ever. -> None, or why it was not said."""
        if getattr(account.get_message_by_id(msg_id).get_snapshot(), "is_bot", False):
            return "from a bot, not told"
        why = self.told.allow(chat_id)
        if why:
            return f"not told, {why}"
        account.get_chat_by_id(chat_id).send_text(line)
        return None

    def tell(self, account, chat_id, msg_id, line):
        """The caller is told LINE in the chat, then the ring is ended, so the
        phone stops and shows the chat. -> what was done, for the log."""
        try:
            why = self.say(account, chat_id, msg_id, line)
            if why:
                return why
            account.get_message_by_id(msg_id).end_call()
        except Exception as e:  # noqa: BLE001 - said by its kind: the ring is left to ring out
            return f"could not be told ({type(e).__name__})"
        return "told in the chat, and the ring ended"

    async def no_line(self, s, why):
        """A call that was taken has no road: its caller is told, and it is
        ended, told or not. One who hung up meanwhile is told nothing."""
        done = "it had ended"
        if not s.closed:
            try:
                done = await asyncio.wait_for(self.loop.run_in_executor(
                    None, self.say, s.account, s.chat_id, s.msg_id, NO_LINE), END_CALL_WAIT_S) or "told in the chat"
            except Exception as e:  # noqa: BLE001 - said by its kind, and the call is ended all the same
                done = f"could not be told ({type(e).__name__})"
        log(f"DEMO call msg {s.msg_id} in chat {s.chat_id}: no line, {why}; {done}")
        await self.end(s, "no line")

    def incoming(self, account, event):
        msg_id, chat_id = int(event.msg_id), int(event.chat_id)
        known = self.known
        # under the demo's lock: the chat is not deleted while its ring is judged
        with known.lock if known is not None else contextlib.nullcontext():
            if known is not None:
                known.touch(chat_id)        # answered or not, the sweep deletes it in its turn
            if msg_id in self.sessions:
                return                      # this very ring, said twice: tell() would end its call
            why = self.refusal(account, chat_id, msg_id)
            if why:
                log(f"DEMO call msg {msg_id} in chat {chat_id}: not answered, {why}")
                return
            past, bad = self.limit(chat_id), demooffer.past(event.place_call_info or "")
            if bad and not past:
                past = bad, NO_LINE     # and it is not one of the chat's calls
            if past:
                done = self.tell(account, chat_id, msg_id, past[1])
                log(f"DEMO call msg {msg_id} in chat {chat_id}: not answered, {past[0]}; {done}")
                return
            now = self.clock()
            self.hour.append(now)
            self.rings.setdefault(chat_id, collections.deque()).append(now)
            s = DemoSession(self, account, chat_id, msg_id=msg_id,
                            offer_sdp=event.place_call_info,
                            has_video=bool(getattr(event, "has_video", False)))
            self.sessions[msg_id] = s

        async def go():
            calls.call_scope(msg_id)
            s.reap = self.loop.call_later(HARD_MAX_S, self._reap, s)
            try:
                await s.run()
            except demoroad.NoRoad as e:
                await self.no_line(s, e)
            except Exception:
                log("session failed:\n" + traceback.format_exc())
                await self.end(s, "setup failed")
        asyncio.run_coroutine_threadsafe(go(), self.loop)

    async def end(self, s, why):
        """The demo ends a call: the core is told (the phone hangs up), then
        it is closed as the bot's own ending."""
        s.bot_ends = True
        try:
            msg = s.account.get_message_by_id(s.msg_id)
            # bounded: an end_call that never returns must not keep the call's place
            await asyncio.wait_for(self.loop.run_in_executor(None, msg.end_call), END_CALL_WAIT_S)
            log(f"DEMO call msg {s.msg_id}: ended ({why})")
        except Exception as e:  # noqa: BLE001
            log(f"end_call failed for msg {s.msg_id}: {e}")
        await s.close(why, by_bot=True)

    def _reap(self, s):
        """HARD_MAX_S after its ring a session is still held: end it."""
        if self.sessions.get(s.msg_id) is not s:
            return
        log(f"DEMO call msg {s.msg_id}: still held {HARD_MAX_S:g}s after its ring, ending it")
        asyncio.ensure_future(self.end(s, "the demo's hard limit"))

    def forget(self, s):
        super().forget(s)
        if self.known is not None:
            self.known.touch(s.chat_id)     # its hour starts at the call's end
        handle, s.reap = getattr(s, "reap", None), None
        if handle is not None:
            handle.cancel()


def wipe(calls_dir) -> int:
    """Remove every call folder a stopped run left. -> how many."""
    n = 0
    try:
        for d in list(calls_dir.iterdir()):
            if d.is_dir() and not d.is_symlink():
                shutil.rmtree(d, ignore_errors=True)
                n += 1
    except OSError:
        pass
    return n


ALLOCATE = aioice_turn.create_turn_endpoint     # aioice's own: a call asks the relay for its address by it


def twice(ask):
    """ASK, and once more when the relay refuses. Each ask has a socket of its
    own, so the second leaves the house by another port: a relay refuses a
    port that still holds an address (437), and a demo that was killed with
    calls up leaves its ports so for ten minutes. A relay that says nothing is
    not asked again: aioice gives the whole of it five seconds."""
    async def asked(*args, **kw):
        try:
            return await ask(*args, **kw)
        except stun.TransactionFailed as e:
            code = e.response.attributes.get("ERROR-CODE", ("no code",))[0]
            log(f"DEMO: the relay refused a call its address ({code}); asking once more")
            return await ask(*args, **kw)
    return asked


def arm(write: Callable[[str], None], transcribe, known=None, turn=None) -> DemoManager:
    """Make calls.py a demo's, in this process: its switches forced, its
    hooks the demo's (a quiet log, no mail), recording fixed off, the relay
    asked twice for an address, a caller's addresses counted, the calls folder
    emptied. -> the started manager. WRITE is the bot's log; KNOWN is
    demo.Known, which a ring and a call's end touch. TURN is demoroad.Turn:
    with none, no call is taken."""
    for name, value in FORCED.items():
        if not hasattr(calls, name):
            raise RuntimeError(f"calls.{name} is gone: the demo forces it, so it must be found")
        setattr(calls, name, value)
    aioice_turn.create_turn_endpoint = twice(ALLOCATE)
    demooffer.install()
    calls._hooks = calls.Hooks(quiet(write), transcribe, refuse_mail)
    calls._switch = recording.Fixed(False, notice=False, spoken=False)
    calls.CALLS_DIR.mkdir(parents=True, exist_ok=True)
    gone = wipe(calls.CALLS_DIR)
    if gone:
        log(f"DEMO: removed {gone} call folder(s) a stopped run left")
    manager = DemoManager()
    manager.known = known
    manager.turn = turn
    manager.start()
    return manager
