"""The session view's follower: what a session's log may show in the chat.

    follower.py LOG [--dry-run]
    follower.py LOG --follow --state DIR --channel NAME --channels-file FILE
                    --title TEXT [--session SID] [--pid PID]
                    [--carry DIR --name TEXT [--new]]

The dry run prints {"events": [...], "skipped": N} and sends nothing.

--follow tails the log and feeds one app in the owner's own chat:

  kept    {"kind": "events-state", "v": 1, "seq": N, "title": T, "events": [...]}
          plus "context_pct": N when the window is known, and "doing" (below)
          by dc-xdc-update: flat events, in order, replayed when the app opens.
  live    {"kind": "live-state", "v": 1, "live": LINE or null, "context_pct": N}
          by dc-xdc-realtime: never kept, lost when the app is closed.

THE GATE is one function for both modes (Gate.events_of): an allow-list, built
from fixed words and a few named fields. A step is a tool's kind and a fixed
label, never a path, file name, command, input or output; then replies, his
heard lines from the pager's carry, and his typed prompts after the
launcher's. Every other record is counted in `skipped`: fail closed. Every
text that leaves passes the scrubber as a backstop.

WHAT THE SEAT SAID ALOUD comes from a second file, the heard log Talk reads
(SaidTail): the `said` rows of this session only, as kept `spoken` events
holding what the mouth PLAYED, so a line he cut shows the words he heard. A
Bash call that is one `mouth say` then shows no step. On with --session.

WHAT THE AGENT IS DOING rides each kept update as "doing", for the line under
its name in the app: {"now": "working", "ask": TITLE}, {"now": "ready"} or
{"now": "ended"}, each with "t", the hour it was so: an update may be of events
long past, or of none, and a computer that was off gets three days of them at
once. The first two come from the log's own marks of a turn (turn_of), never
from its age: a test run of 20 minutes is still a turn. The title is the one the
worktag hung on the session's pane, scrubbed, and there is none when nothing
hung one. A turn that ends without a word, and the session's end, send an update
of no events. It goes to the owner's own chat alone, as everything here: a title
may name private work.

THE DOOR is on both sides. Here: the follower binds only through a channels
NAME whose line is an address with a pinned key (never chat:N, which may be a
group), sends only to the message it bound, reads that line again before every
send, and closes on any refusal. In the bot: the chat must be the 1:1 of the
contact holding that key, checked at the moment it sends.

State is the session's own: DIR holds the pid, the bound message, the log
offset and seq, and view.lock, locked while the follower runs: the bot ends
the app's heard feed when nobody holds it. What goes out is kept first, one
event a line, in sent.jsonl; the state holds each app's place in it, the lines
sent there. A restart resumes from the offset and sends the lines past the
place. The seq is the clock's second, or one more than the last: it grows from
app to app, and an app drops a seq it has already drawn. With --carry the app
is the seat's, not the session's: that DIR, one for each seat and channel,
holds the bound message, its key, seq, page and count of updates (carry.json)
and the one view.lock, and the next session writes on in the same app. The log
offset, sent.jsonl and the places stay the session's own. A session that finds
the lock held sends an app of its own and says so there (newer.json).

THE MOVE: with the carry held, the view goes where he looks. The bot writes the
app he opened last in each chat to xdc-open.json, beside the channels file;
when that is another app than the one written to, and the bot heard of it after
the seat last sent one, the follower moves there and sends again what that app
has not had: the live state first, then an update each GAP, for the bot's one
account carries his calls' signals too. Refused there, it goes back. Standard
library only.
"""
import argparse
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time
import zipfile
from datetime import date

from sessionphone import apps, viewlock
from sessionphone.view.extract import summary  # the same summary line the spike draws

HERE = os.path.dirname(os.path.abspath(__file__))

# The pager's heard carry: a [heard ...] line, maybe an [UNVERIFIED ...] line or,
# on the owner's own call, an [ON A CALL ...] one,
# then "(on the call) TEXT" up to the blank line before ---.
# A pager since sessionmail's carry marks puts every line of the mail behind
# "> ", so a mail that quotes such a line can't pass for one: all of it marked,
# or none of it. A bare [heard ...] line is the pager's own either way.
HEARD = re.compile(
    r"^\[heard[^\n]*\n(?:\[(?:UNVERIFIED|ON A CALL)[^\n]*\n)?"
    r"(?P<mark>> )?\((?P<where>on the call|in chat)\) (?P<words>[^\n]*)\n(?(mark)>)\n(?(mark)> )---",
    re.MULTILINE)

# A line heard by a microphone (his AirPods, the room) has another form: the
# device is named in the header, and the words are the ONE line under it (and
# under the [UNVERIFIED ...] line), behind "> " or not. A line that starts with
# [ or ( is not his words: a next header, or the call form above.
HEARD_MIC = re.compile(
    r"^\[heard(?: UNVERIFIED)? \d\d:\d\d(?::\d\d)? (?P<device>[a-z][a-z0-9+-]{0,23})\] \((?:carry|ride)\)\n"
    r"(?:\[UNVERIFIED[^\n]*\n)?(?:> )?(?P<words>[^\n\[(>][^\n]*)$",
    re.MULTILINE)

# The scrubber: a backstop behind the gate, on every text that leaves. One
# pattern per kind of secret; the test removes each in turn and sees its case
# leak. Narrow on purpose: prose such as "token: none" is left alone.
REMOVED = "[removed]"
SCRUB = [
    ("authorization", re.compile(r"(?i)\b(authorization\s*:\s*(?:basic|digest|token)\s+)\S+"), r"\1" + REMOVED),
    ("bearer", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1" + REMOVED),
    ("sk", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), REMOVED),
    ("github", re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}"), REMOVED),
    ("slack", re.compile(r"\bxox[abp]-[A-Za-z0-9-]{10,}"), REMOVED),
    ("pem", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL),
     REMOVED),
    ("assign", re.compile(r"(?i)\b((?:password|passwd|token|secret|api[_-]?key)=)\S+"), r"\1" + REMOVED),
]


def scrub(text):
    # Half an emoji (a lone \ud83d in the log) is in no UTF-8: it would stop the view at its first write.
    text = text.encode("utf-8", "replace").decode("utf-8")
    for _name, pattern, put in SCRUB:
        text = pattern.sub(put, text)
    return text


LABEL_MAX = 200


def step_of(block):
    """One tool call as {kind, label}: fixed words, a description at most."""
    step = _step_of(block)
    if len(step["label"]) > LABEL_MAX:
        step["label"] = step["label"][:LABEL_MAX] + "..."
    return step


def _step_of(block):
    name = block.get("name") or ""
    inp = block.get("input") or {}
    if not isinstance(inp, dict):
        inp = {}
    if name == "Bash":
        desc = inp.get("description")
        if isinstance(desc, str) and desc.strip():
            return {"kind": "command", "label": desc.strip()}
        return {"kind": "command", "label": "Ran a command"}
    if name == "Read":
        return {"kind": "read", "label": "Read a file"}
    if name in ("Edit", "Write", "NotebookEdit"):
        return {"kind": "edit", "label": "Edited a file"}
    if name == "Agent":
        desc = inp.get("description")
        return {"kind": "agent", "label": "Agent: " + (desc if isinstance(desc, str) and desc else "a task")}
    if name == "Skill":
        return {"kind": "tool", "label": "Used a skill"}
    return {"kind": "tool", "label": str(name) or "Used a tool"}


def heard_of(content):
    """Only the heard carries in a hook's content strings."""
    out = []
    for chunk in content if isinstance(content, list) else [content]:
        if not isinstance(chunk, str):
            continue
        for m in HEARD.finditer(chunk):
            text = m["words"].strip()
            if text:
                out.append((m["where"], text, True))
        for m in HEARD_MIC.finditer(chunk):
            text = m["words"].strip()
            if text:
                out.append(("by " + m["device"], text, True))
    return out


def say_only(block):
    inp = block.get("input")
    command = inp.get("command") if isinstance(inp, dict) else None
    return block.get("name") == "Bash" and isinstance(command, str) and bool(SAY_ONLY.match(command))


class Gate:
    """One log record in, the flat events it may show out. An empty list is a
    record that shows nothing: the caller counts it as skipped. The one thing
    it remembers is whether the launcher's prompt, the first human one, has
    gone by."""

    def __init__(self, first_prompt_seen=False, drop_say=False):
        self.first_prompt_seen = bool(first_prompt_seen)
        self.drop_say = bool(drop_say)      # the said tail shows those lines

    def events_of(self, d):
        if not isinstance(d, dict) or d.get("isSidechain"):
            return []
        kind = d.get("type")
        ts = d.get("timestamp", "")
        ts = ts if isinstance(ts, str) else ""
        out = []

        if kind == "attachment":
            att = d.get("attachment") or {}
            if isinstance(att, dict) and att.get("type") == "hook_additional_context":
                for where, text, unverified in heard_of(att.get("content")):
                    out.append({"type": "heard", "t": ts, "where": where,
                                "text": scrub(text), "unverified": unverified})
            elif isinstance(att, dict) and att.get("type") == "queued_command":
                # A line he typed while the seat worked: the log keeps it as
                # an attachment, never as a user record. Only a human's
                # prompt; a task notice or a command stays out.
                origin = att.get("origin") or {}
                text = att.get("prompt")
                if (isinstance(origin, dict) and origin.get("kind") == "human"
                        and att.get("commandMode") == "prompt" and self.first_prompt_seen
                        and isinstance(text, str) and text.strip()):
                    out.append({"type": "prompt", "t": ts, "text": scrub(text.strip())})

        elif kind == "user":
            origin = d.get("origin") or {}
            content = (d.get("message") or {}).get("content")
            if (isinstance(origin, dict) and origin.get("kind") == "human"
                    and not d.get("isMeta") and isinstance(content, str)):
                if not self.first_prompt_seen:
                    self.first_prompt_seen = True  # the launcher's: never out
                elif content.strip():
                    out.append({"type": "prompt", "t": ts, "text": scrub(content.strip())})

        elif kind == "assistant":
            content = (d.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                bt = block.get("type")
                if bt == "text":
                    text = block.get("text")
                    text = text.strip() if isinstance(text, str) else ""
                    if text and text != "No response requested.":
                        out.append({"type": "reply", "t": ts, "text": scrub(text)})
                elif bt == "tool_use":
                    if self.drop_say and say_only(block):
                        continue
                    step = step_of(block)
                    out.append({"type": "step", "t": ts, "kind": step["kind"],
                                "label": scrub(step["label"])})
        return out


# How a turn's last answer says that it is the last. A cut one ("max_tokens")
# goes on, and Claude Code writes `turn_duration` when a turn is truly over.
TURN_OVER = {"end_turn", "stop_sequence", "refusal"}


def turn_of(d):
    """Whether this record says that a turn is on (True) or over (False). None:
    it says nothing of it. Another agent's records (a sidechain) never do, nor
    does a compaction's summary: one that came after a turn's end has no turn
    after it, and one in a turn changes nothing."""
    if not isinstance(d, dict) or d.get("isSidechain") or d.get("isCompactSummary"):
        return None
    kind, msg = d.get("type"), d.get("message")
    msg = msg if isinstance(msg, dict) else {}
    if kind == "system":
        return False if d.get("subtype") == "turn_duration" else None
    if kind == "assistant":
        return msg.get("stop_reason") not in TURN_OVER
    if kind != "user" or d.get("isMeta"):
        return None
    said = msg.get("content")
    if isinstance(said, list) and said and isinstance(said[0], dict):
        said = said[0].get("text")
    if isinstance(said, str):
        if said.startswith("[Request interrupted by user"):
            return False
        if said.startswith(("<command-", "<local-command-")):
            return None         # /context and its like: no turn comes of it
    return True


def payloads_of(path):
    """The dry run: the whole log's events, a run of steps folded into one."""
    events, skipped, steps, gate = [], 0, None, Gate()

    def close_steps():
        nonlocal steps
        if steps:
            events.append({"type": "steps", "t": steps["t"], "items": steps["items"],
                           "summary": summary(steps["items"])})
        steps = None

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            flat = gate.events_of(d)
            if not flat:
                skipped += 1
            for e in flat:
                if e["type"] == "step":
                    if steps is None:
                        steps = {"t": e["t"], "items": []}
                    steps["items"].append({"kind": e["kind"], "label": e["label"]})
                else:
                    close_steps()
                    events.append(e)
    close_steps()
    return {"events": events, "skipped": skipped}


# ---- what the seat said aloud -----------------------------------------------

HEARD_DIR = os.path.expanduser("~/.voicemode/logs/conversations")

# A Bash call that is one `mouth say` and nothing else: its words come from
# the heard log as what was PLAYED, so the step itself shows nothing. Anything
# that could run or move something else ($, a backtick, a redirect, a
# bracket, a second command) keeps its step: it fails toward showing.
SAY_ONLY = re.compile(r"\s*mouth say\b[^;&|\n$`<>()]*\Z")


def words_key(text):
    """A line's words alone, for telling one line from another: no case, no marks."""
    return re.sub(r"[^a-z0-9]+", "", str(text).casefold())


class SaidTail:
    """The heard log's `said` rows of ONE session: what the mouth played of
    each line, the file Talk reads. A row of another session, a row with no
    played text, or a row at or under the seq already taken: nothing. The
    first read of a tail that has taken nothing skips what is already there:
    the view starts now, it does not replay the day."""

    def __init__(self, session, after_seq=None, logdir=HEARD_DIR, today=date.today):
        self.session, self.seq, self.logdir, self.today = session, after_seq, logdir, today
        self.path, self.pos = None, 0
        self.turns = {}     # words_key of each mic turn in the log -> its speakers not yet used, each a str or None

    def mic_turn(self, text):
        """(a mic turn with these words is in the heard log, who it says spoke).
        Each turn backs one line: a found turn is used up, so a mail quoting
        a real line of the user's finds none left."""
        key = words_key(text)
        left = self.turns.get(key) if key else None
        if not left:
            return False, None
        return True, left.pop(0)

    def read(self):
        path = os.path.join(self.logdir, f"heard_{self.today():%Y-%m-%d}.jsonl")
        if path != self.path:               # the first read, or midnight
            self.path, self.pos = path, 0
        fresh = self.seq is None
        if fresh:
            self.seq = 0
        try:
            with open(path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
        except OSError:
            return []
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self.pos += end + 1
        out = []
        for raw in data[:end + 1].split(b"\n")[:-1]:
            try:
                d = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("kind") == "turn" and d.get("source") == "mic":
                speaker = d.get("speaker")      # every one, the day's too: a line is checked against them
                self.turns.setdefault(words_key(d.get("text") or ""), []).append(
                    speaker if isinstance(speaker, str) else None)
                while len(self.turns) > 2000:
                    self.turns.pop(next(iter(self.turns)))
            seq = d.get("seq") if isinstance(d, dict) else None
            if not isinstance(seq, int) or isinstance(seq, bool) or seq <= self.seq:
                continue
            if fresh:
                self.seq = seq
                continue
            if d.get("kind") != "said" or d.get("session") != self.session:
                continue
            text = d.get("text_played_est")
            if not isinstance(text, str) or not text.strip():
                continue
            self.seq = seq
            ts, device = d.get("ts"), d.get("device")
            on_call = isinstance(device, str) and device.startswith("call:")
            out.append((seq, {"type": "spoken", "t": ts if isinstance(ts, str) else "",
                              "text": scrub(text.strip()),
                              "where": "on the call" if on_call else "aloud",
                              "cut": d.get("cut") is True}))
        return out


# ---- the door --------------------------------------------------------------

class DoorClosed(Exception):
    """Nothing may be sent: the reason is the message."""


NAME = re.compile(r"^[a-z0-9_][a-z0-9_-]*$")
KEY = re.compile(r"^key:([0-9A-Fa-f]{40})$")


def owner_line(channels_file, name):
    """The (address, key) of NAME's line in the bot's channels file, when that
    line is an address with a pinned key: the one kind of line the bot passes
    only for a 1:1 chat. A chat:N line (it may be a group), a line with no key,
    a NAME listed twice, or a list others can write: DoorClosed."""
    if not NAME.match(name or "") or name.isdigit():
        raise DoorClosed(f"channel {name!r} is no name the bot lists: lowercase "
                         "[a-z0-9_-], not all digits, not starting with '-'")
    try:
        mode = os.stat(channels_file).st_mode
        with open(channels_file, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise DoorClosed(f"the channels list cannot be read ({e.__class__.__name__})")
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise DoorClosed("the channels list is writable by group or others")
    found = []
    for line in lines:
        tokens = line.split("#", 1)[0].split()
        if len(tokens) >= 2 and tokens[0] == name:
            found.append(tokens)
    if len(found) != 1:
        raise DoorClosed(f"channel {name!r} is listed {len(found)} times, not once")
    tokens = found[0]
    target = tokens[1]
    if target.lower().startswith("chat:") or "@" not in target:
        raise DoorClosed(f"channel {name!r} is a chat id line, which may be a group: "
                         "only an address line with a pinned key is the owner's own chat")
    m = KEY.match(tokens[2]) if len(tokens) >= 3 else None
    if not m:
        raise DoorClosed(f"channel {name!r} has no key pinned to its address")
    return target.lower(), m.group(1).upper()


# ---- the senders -----------------------------------------------------------

class Refused(Exception):
    """A dc-* tool did not send: its exit and last line."""


class Late(Refused):
    """No bot said yes or no in time: it may have the job, or not."""


SENT = re.compile(r"to chat (\d+), msg (\d+)")


class DcSender:
    """The bot's documented tools, as subprocesses. The caller's environment
    (DC_PROFILE, DC_AGENT, DC_ROOT or DC_OUTBOX) says which bot."""

    def __init__(self, run=subprocess.run, popen=subprocess.Popen, timeout=40):
        self.run, self.popen, self.timeout, self.flying = run, popen, timeout, None
        self.view = None        # the lock this view holds: the feed it binds ends with it

    def _go(self, argv, env=None):
        try:
            r = self.run(argv, capture_output=True, text=True, timeout=self.timeout,
                         env=dict(os.environ, **(env or {})))
        except subprocess.TimeoutExpired:
            raise Late(f"{argv[0]} gave no answer in {self.timeout} s")
        except OSError as e:
            raise Refused(f"{argv[0]} did not run: {e.__class__.__name__}")
        if r.returncode != 0:
            last = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
            # 4: the bot has the job and wrote no answer. NOT TAKEN: it was busy, or is not up.
            late = r.returncode == 4 or "NOT TAKEN" in last[0]
            raise (Late if late else Refused)(f"{argv[0]} exit {r.returncode}: {last[0][:200]}")
        return r.stdout

    def send_file(self, channel, path, text):
        # A busy bot (a call, a reload) took a send's job at 13 s, after the tool's
        # 10 s gave up: the app arrived with its follower dead. Wait 30 s.
        m = SENT.search(self._go(["dc-send-file", channel, path, text],
                                 env={"DC_TAKEN_WAIT": "30"}))
        if not m:
            raise Refused("dc-send-file gave no chat and message id")
        return int(m.group(1)), int(m.group(2))

    def update(self, msg_id, payload, summary_line):
        self._go(["dc-xdc-update", str(int(msg_id)), json.dumps(payload, ensure_ascii=False)],
                 env={"DC_XDC_SUMMARY": summary_line, "DC_TAKEN_WAIT": "30"})   # the same busy bot

    def realtime(self, msg_id, payload):
        """Fire and go on: the tool waits up to 30 s for the bot's sender, and
        a live line is not worth holding a kept update for. One in flight at
        most; a new one while it flies is dropped (the next beat carries the
        state). -> whether it was started."""
        if self.flying is not None and self.flying.poll() is None:
            return False
        try:
            self.flying = self.popen(
                ["dc-xdc-realtime", str(int(msg_id)), json.dumps(payload, ensure_ascii=False)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            raise Refused(f"dc-xdc-realtime did not run: {e.__class__.__name__}")
        return True

    def feed(self, msg_id, on):
        """Bind the app to the bot's heard feed, or let it go. Binding one that
        is bound, and stopping one that is not, are both fine to the bot."""
        self._go(["dc-xdc-realtime", "--feed", str(int(msg_id))] + ([] if on else ["--stop"]),
                 env={"DC_TAKEN_WAIT": "30", **({"DC_XDC_FEED_VIEW": self.view} if on and self.view else {})})


# ---- the carry: one app from session to session -----------------------------

CARRY_FILE = "carry.json"
NEWER_FILE = "newer.json"
OPEN_FILE = "xdc-open.json"     # the bot's, beside the channels file: the app he opened last in each chat
SENT_FILE = "sent.jsonl"        # in the state folder: every event that goes out, one a line
CARRY_WAIT_S = 5.0      # the last session may still be saying its goodbye
LAST_WORD_S = 4         # which it does within that time
CARRY_LIMIT = 5000      # updates in one app: every one is replayed when it opens
COUNTS_MAX = 20         # the other apps whose count of updates is kept
CARRIED = ("channel", "key", "chat_id", "msg_id", "seq", "page")


def page_sum(page=None):
    """The sha256 of the page build_app packs: another page is another app."""
    with open(page or str(apps.app_dir("session-view") / "index.html"), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def number(v):
    return isinstance(v, int) and not isinstance(v, bool)


def count_of(kept):
    """The updates in the app KEPT names. A carry from before the count was
    kept has its seq, which was that count."""
    return kept["updates"] if number(kept.get("updates")) else kept["seq"]


def whole(kept):
    """Whether a carry names an app to write on in: every field there, and the
    message and the seq numbers. A file cut short or written by a hand must
    not stop every session of the seat at its start: it is no carry."""
    return all(k in kept for k in CARRIED) and number(kept["msg_id"]) and number(kept["seq"])


def fresh_reason(kept, channel, key, page, newer, new=False, limit=CARRY_LIMIT):
    """Why a new app must be sent, or None to carry on in the one KEPT names."""
    if new:
        return "asked for"
    if not whole(kept):
        return "no carry"
    if kept["channel"] != channel or kept["key"] != key:
        return "another key"
    if kept["page"] is not None and kept["page"] != page:     # None: he chose that app by opening it
        return "another page"
    if count_of(kept) >= limit:
        return "full"
    if newer is not None and newer > kept["msg_id"]:
        return "a newer app"
    return None


def _json_v1(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("v") == 1 else {}


def _write_whole(path, data):
    tmp = f"{path}.{os.getpid()}.tmp"       # newer.json is written with no lock: no shared temp name
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


class Carry:
    """A seat's folder for one channel: the app its sessions share, and the
    lock that lets one of them at a time write in it."""

    def __init__(self, path, wait=CARRY_WAIT_S):
        self.path, self.wait, self.lock = os.path.abspath(path), wait, None
        self.lock_path = os.path.join(self.path, viewlock.FILE)
        self.carry_path = os.path.join(self.path, CARRY_FILE)
        self.newer_path = os.path.join(self.path, NEWER_FILE)

    def take(self):
        try:
            os.makedirs(self.path, mode=0o700, exist_ok=True)
            self.lock = viewlock.take(self.lock_path, self.wait)
        except OSError:
            return False
        return True

    def read(self):
        return _json_v1(self.carry_path)

    def write(self, data):
        if self.lock is None:
            raise RuntimeError("the carry is written only under its lock")
        _write_whole(self.carry_path, data)

    def newer(self):
        """The app a session sent while another held the lock, if any did."""
        n = _json_v1(self.newer_path).get("msg_id")
        return n if number(n) else None

    def note_newer(self, msg_id):
        _write_whole(self.newer_path, {"v": 1, "msg_id": msg_id})

    def clear_newer(self):
        try:
            os.unlink(self.newer_path)
        except FileNotFoundError:
            pass

    def release(self):
        if self.lock is not None:
            self.lock.close()
            self.lock = None


# ---- the follower ----------------------------------------------------------

CUT = "\n\n(cut: too long for one update)"


class Follower:
    POLL = 0.25         # seconds between passes over the log
    FIRST_WAIT = 1.5    # a first event waits this long for company
    GAP = 2.0           # kept updates are at least this far apart
    LATE_MAX = 60.0     # and this far at most, while no bot answers
    MAX_BYTES = 60000   # one kept update's events, encoded
    LIVE_GAP = 2.0      # live states are at least this far apart
    LIVE_BEAT = 10.0    # while working, the live state is said again this often
    WORKING_S = 90.0    # a log untouched this long is not working
    WINDOW_S = 30.0     # the context window is asked this often at most
    DOOR_S = 10.0       # the owner's key is looked at this often, with nothing to send too
    ASK_S = 10.0        # the title of its ask is asked this often at most
    REST_S = 5.0        # a turn that ended, or began, with no event to say it: told after this long
    SAVE_S = 5.0        # an offset that moved with nothing to send is saved this often

    def __init__(self, log_path, state_dir, sender, channels_file, channel, title,
                 clock=time.monotonic, wall=time.time, window=None, note=None, said=None,
                 carry=None, ask=None):
        self.log_path, self.state_dir, self.sender = log_path, state_dir, sender
        self.channels_file, self.channel, self.title = channels_file, channel, scrub(str(title))[:60]
        self.clock, self.wall, self.window, self.ask = clock, wall, window, ask
        self.note = note or (lambda line: None)
        self.carry = carry      # the seat's Carry, its lock held, or None: the app is this session's own
        self.started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.wall()))
        os.makedirs(state_dir, exist_ok=True)
        self.state_path = os.path.join(state_dir, "state.json")
        self.state = {"v": 1, "channel": channel, "key": None, "chat_id": None, "msg_id": None,
                      "offset": 0, "seq": 0, "first_prompt_seen": False, "skipped": 0,
                      "heard_seq": None,
                      "turn": None,     # whether a turn is on, as the log said last
                      "told": None,     # what the last update taken said it was doing
                      "lines": None,    # how many of sent.jsonl's lines this state knows
                      "apps": {}}       # message id -> its place: the lines sent to it
        self.sent_path = os.path.join(state_dir, SENT_FILE)
        for path in (self.state_path, self.sent_path, os.path.join(state_dir, "follower.log")):
            try:
                os.chmod(path, 0o600)
            except FileNotFoundError:
                pass
        if carry is not None:
            self.state["page"] = None       # only a run with a carry writes it: disown() looks
        # The seat's, kept in carry.json: the updates in this app and in the
        # others it wrote to, the longest unused first, and when it last sent one.
        self.updates, self.counts, self.sent_at = 0, {}, 0
        loaded = False
        try:
            with open(self.state_path, encoding="utf-8") as f:
                kept = json.load(f)
            if isinstance(kept, dict) and kept.get("v") == 1:
                self.state.update({k: v for k, v in kept.items() if carry is None or k not in CARRIED})
                loaded = True
                if self.state.pop("marked", False) and "apps" not in kept:
                    # A state from before sent.jsonl: this app has the session
                    # event already, and nothing on file to count it by.
                    self.state["apps"] = {str(kept.get("msg_id")): {"place": 0, "begun": True}}
        except (OSError, ValueError):
            pass
        self.open_sent(loaded)
        self.open_path = os.path.join(os.path.dirname(os.path.abspath(channels_file)), OPEN_FILE)
        self.open_seen, self.open_chats = None, {}      # the bot's file when last read, and what it held
        self.back = None        # after a move, until an update is taken there: the app to go back to
        # said: (session id, the heard log's folder). What this session's mouth
        # played, as kept `spoken` events; state keeps the last seq sent.
        self.said = SaidTail(said[0], self.state["heard_seq"], said[1]) if said else None
        self.gate = Gate(self.state["first_prompt_seen"], drop_say=self.said is not None)
        self.pos = int(self.state["offset"])
        # one per record: (end offset, [events], prompt seen, skipped before it, heard seq or None)
        self.pending = []
        self.pending_skipped = 0    # records read since the last entry that showed nothing
        self.pending_since = None
        self.last_flush = float("-inf")
        self.last_save = float("-inf")
        self.last_live = float("-inf")
        self.door_at = float("-inf")
        self.live_sent = None
        self.last_type = None
        self.last_label = None
        self.pct = None
        self.pct_at = float("-inf")
        self.title_now, self.title_at = None, float("-inf")     # of the ask it holds
        self.untold_since = None    # when `told` first was not what it is doing
        self.over = False           # the session has ended
        self.closed = None
        self.late = None        # (payload, summary line, place after it) of an update no bot answered
        self.unheard = False    # the last word was one of those
        self.wait = self.GAP    # to the next update: longer while no bot answers
        self.lock = None        # view.lock, held while this view feeds his live words
        self.rebind = None      # sends a new app when the bot refuses this run's first update
        self.rebound = False
        self.confirmed = False  # an update of this run was taken

    # -- state

    def save(self):
        _write_whole(self.state_path, self.state)
        if self.carry is not None:
            self.carry.write({"v": 1, **{k: self.state[k] for k in CARRIED}, "updates": self.updates,
                              "counts": self.counts, "sent_at": self.sent_at})
        self.last_save = self.clock()

    def inherit(self, kept):
        """What the seat's carry says beyond its app: true in a new app too."""
        self.updates = count_of(kept)
        counts = kept.get("counts")
        self.counts = {k: n for k, n in counts.items() if number(n)} if isinstance(counts, dict) else {}
        self.sent_at = kept["sent_at"] if number(kept.get("sent_at")) else 0
        self.state["msg_id"] = kept["msg_id"]

    def adopt(self, kept):
        """Write on in the app the seat's last session sent."""
        self.inherit(kept)
        self.state.update({k: kept[k] for k in CARRIED})

    def turn_to(self, msg_id):
        """Name another app, or None, as the one written to; the count of the
        one left is put by."""
        old = self.state["msg_id"]
        if old is not None:
            self.counts.pop(str(old), None)
            self.counts[str(old)] = self.updates
        self.updates = self.counts.pop(str(msg_id), 0)
        while len(self.counts) > COUNTS_MAX:
            self.counts.pop(next(iter(self.counts)))
        self.state["msg_id"] = msg_id
        self.state["told"] = None
        self.answered()

    # -- what went out

    def open_sent(self, loaded):
        """Where each line of sent.jsonl ends. Lines the state does not know (a
        stop between the two writes) are cut off: their records are read again."""
        try:
            with open(self.sent_path, "rb") as f:
                data = f.read()
        except FileNotFoundError:
            data = b""
        self.ends = [0]
        for line in data.splitlines(keepends=True) if loaded else ():
            if not line.endswith(b"\n"):
                break
            self.ends.append(self.ends[-1] + len(line))
        known = self.state["lines"]
        if number(known) and known >= 0:
            del self.ends[known + 1:]
        if len(data) > self.ends[-1]:
            os.truncate(self.sent_path, self.ends[-1])
        self.state["lines"] = len(self.ends) - 1
        apps_ = self.state["apps"]
        # a place past the file's end would hold back every line up to it
        self.state["apps"] = {
            k: dict(a, place=max(0, min(a["place"], self.state["lines"])))
            for k, a in apps_.items() if isinstance(a, dict) and number(a.get("place"))
        } if isinstance(apps_, dict) else {}

    def app(self):
        """This app's entry: its place, and until its first update what that must say."""
        return self.state["apps"].get(str(self.state["msg_id"])) or {"place": 0}

    def behind(self):
        return self.app()["place"] < self.state["lines"]

    # -- the door

    def door(self):
        """The line as it is NOW, against the key bound at the start."""
        if self.closed:
            raise DoorClosed(self.closed)
        if self.state["channel"] != self.channel:
            raise DoorClosed("this state was bound through another channel")
        _addr, key = owner_line(self.channels_file, self.channel)
        if self.state["msg_id"] is not None and self.state["key"] is None:
            raise DoorClosed("a bound message with no key bound")
        if self.state["key"] is not None and key != self.state["key"]:
            raise DoorClosed(f"channel {self.channel!r} is pinned to another key than at binding")
        return key

    def close(self, why):
        self.closed = str(why)
        self.note(f"closed: {self.closed}")

    def bind(self, app_path, text):
        """Send the app once, by NAME, and keep what the bot said it became."""
        if self.state["msg_id"] is not None:
            return self.state["msg_id"]
        try:
            key = self.door()
            chat_id, msg_id = self.sender.send_file(self.channel, app_path, text)
        except (DoorClosed, Refused) as e:
            self.close(e)
            raise DoorClosed(self.closed)
        self.state.update(key=key, chat_id=chat_id, msg_id=msg_id)
        if self.carry is not None:
            self.state["page"] = page_sum()
            self.updates, self.sent_at = 0, int(self.wall())
        self.save()
        self.note(f"bound: chat {chat_id}, msg {msg_id}")
        return msg_id

    def fresh(self, app_path, text):
        """Forget the bound app and send another. The seq goes on: he may open
        the old app again, and it draws only a seq above its last."""
        self.turn_to(None)
        self.state.update(key=None, chat_id=None)
        return self.bind(app_path, text)

    def words(self, on):
        """His words as he speaks them, which the page draws from the bot's
        heard feed and from nowhere else. Best effort: the bot asks the owner's
        own consent (DC_XDC_FEED_CHATS), and its no is noted with its reason
        while the view goes on. A bot holds two feeds at most, so the end lets
        go of this one. The lock taken first says this view lives: with no
        goodbye (a kill, a power cut) the bot sees it free and ends the feed.
        So a bot that left the last word unanswered is not asked again at the
        end: the next session waits for this one's folder meanwhile.
        -> whether it was done."""
        if self.state["msg_id"] is None:
            return False
        try:
            if on:
                self.door()
                self.hold()
            elif self.unheard:
                raise Refused("the bot is silent, and ends them itself once this view has let go")
            self.sender.feed(self.state["msg_id"], on)
        except (DoorClosed, Refused) as e:
            self.note(f"live words {'not confirmed' if on else 'may still be on'}: {e}")
            return False
        finally:
            if not on and self.lock is not None:
                self.lock.close()
                self.lock = None
        self.note(f"live words {'on' if on else 'off'}")
        return True

    def hold(self):
        if self.carry is not None:      # its lock, held since the start, says this view lives
            self.sender.view = self.carry.lock_path
            return
        path = os.path.abspath(os.path.join(self.state_dir, viewlock.FILE))
        if self.lock is None:
            try:
                self.lock = viewlock.take(path)
            except OSError as e:    # never bound without it: that feed would outlive a killed view
                raise Refused(f"{path} cannot be locked ({e.__class__.__name__})")
        self.sender.view = path

    # -- reading

    def read(self):
        rows = self.said.read() if self.said is not None else []    # first: the log's lines are checked against it
        self.read_log()
        if self.said is None:
            return
        if self.state["heard_seq"] is None:     # the start: nothing older is ever sent
            self.state["heard_seq"] = self.said.seq if not rows else rows[0][0] - 1
            self.save()                         # on disk at once: a stop before any flush keeps it
        for seq, event in rows:
            if self.pending_since is None:
                self.pending_since = self.clock()
            self.pending.append((self.pos, [event], self.gate.first_prompt_seen, self.pending_skipped, seq))
            self.pending_skipped = 0            # last_type stays: speaking mid-work is still working

    def heard_by_mic(self, e):
        """A line a hook says a microphone heard is kept only when the heard log
        holds a mic turn with those words: a mail that quotes such a header is
        not the user's voice. The log also says who spoke,
        when it knows: a video's sound has no speaker."""
        if e["type"] != "heard" or not e["where"].startswith("by "):
            return True
        found, speaker = self.said.mic_turn(e["text"])
        if found:
            e["speaker"] = speaker
        return found

    def read_log(self):
        """Whole new lines only; a half-written line waits for its end."""
        try:
            with open(self.log_path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        offset = self.pos
        for raw in data[:end + 1].split(b"\n")[:-1]:
            offset += len(raw) + 1
            line = raw.decode("utf-8", errors="replace")
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                record = None
            flat = self.gate.events_of(record)
            turn = turn_of(record)
            if turn is not None:
                self.state["turn"] = turn
            if self.said is not None:
                flat = [e for e in flat if self.heard_by_mic(e)]
            if not flat:
                self.pending_skipped += 1
                continue
            if self.pending_since is None:
                self.pending_since = self.clock()
            self.pending.append((offset, flat, self.gate.first_prompt_seen, self.pending_skipped, None))
            self.pending_skipped = 0
            self.last_type = flat[-1]["type"]
            if flat[-1]["type"] == "step":
                self.last_label = flat[-1]["label"]
        self.pos = offset

    # -- kept updates

    @staticmethod
    def summary_line(events):
        last = events[-1]
        if last["type"] == "step":
            return last["label"][:60]
        if last["type"] == "spoken":
            return "Spoke"
        return "Replied" if last["type"] == "reply" else "Heard you"

    def batch(self):
        """The events read and not yet kept. A single record over the limit has
        its texts cut."""
        events = []
        for _offset, flat, _seen, _skipped, _heard in self.pending:
            if len(json.dumps(flat, ensure_ascii=False).encode("utf-8")) > self.MAX_BYTES:
                room = max(200, self.MAX_BYTES // len(flat) - 400)
                flat = [dict(e, text=e["text"][:room] + CUT) if len(e.get("text", "")) > room else e
                        for e in flat]
            events += flat
        return events

    def session_event(self):
        return {"type": "session", "title": self.title, "at": self.started}

    def answered(self):
        """The bot said yes or no, or another app is written to now."""
        self.late, self.wait = None, self.GAP

    def update(self, payload, summary_line):
        """One kept update, under the next seq: the clock's second, or one more
        than the last when that is not above it. The seq is spent before the
        send: a send that may have gone, then a restart, resends under a new
        seq, never a seq the page has drawn (twice at worst,
        never a loss). A late one goes again as it was, under its own seq: a
        page that has drawn it drops it."""
        if self.late is None:
            self.state["seq"] = max(self.state["seq"] + 1, int(self.wall()))
            self.updates += 1
            self.save()
        self.door()
        self.sender.update(self.state["msg_id"], dict(payload, seq=self.state["seq"]), summary_line)
        self.answered()
        self.confirmed = True
        self.back = None

    def flush(self):
        if self.pending:
            self.keep(self.batch())
        self.pending_since = None
        self.deliver()

    def keep(self, events):
        """Put the EVENTS of all that is read on file, and only then call it
        read. The file first: a stop between the two reads those records again."""
        lines = [(json.dumps(e, ensure_ascii=False) + "\n").encode("utf-8") for e in events]
        with open(os.open(self.sent_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as f:
            f.write(b"".join(lines))
        for line in lines:
            self.ends.append(self.ends[-1] + len(line))
        self.state["lines"] = len(self.ends) - 1
        done, self.pending = self.pending, []
        if done:
            self.state["offset"] = done[-1][0]
            self.state["first_prompt_seen"] = done[-1][2]
            self.state["skipped"] += sum(d[3] for d in done)
            heard = [d[4] for d in done if d[4] is not None]
            if heard:
                self.state["heard_seq"] = max(heard)
        self.save()

    def next_events(self):
        """-> the events of the next update to this app, and its place after it.
        None when it has them all: the update says what the agent is doing."""
        app = self.app()
        place, events, size = app["place"], [], 0
        if not self.behind():
            return events, place
        if self.carry is not None and place == 0 and not app.get("begun"):
            events.append(dict(self.session_event(), **({"moved": True} if app.get("moved") else {})))
            size = len(json.dumps(events, ensure_ascii=False).encode("utf-8"))
        end = place + 1         # one line at least, whatever its size
        # a line's newline and one more are the ", " between two events
        size += self.ends[end] - self.ends[place] + 1
        while end < self.state["lines"] and size + self.ends[end + 1] - self.ends[end] + 1 <= self.MAX_BYTES:
            size += self.ends[end + 1] - self.ends[end] + 1
            end += 1
        with open(self.sent_path, "rb") as f:
            f.seek(self.ends[place])
            data = f.read(self.ends[end] - self.ends[place])
        return events + [json.loads(line) for line in data.split(b"\n")[:-1]], end

    def deliver(self):
        """Send this app the next update of what it has not had: tick() sends
        the rest, one each GAP. A refused one sends that of the app turned to.
        One that no bot answered goes again at a later pass, before any other."""
        sent = False
        while (self.behind() or self.late or self.untold()) and not sent:
            payload, line, end = self.late or self.next_update()
            try:
                try:
                    self.update(payload, line)
                except Late as e:
                    self.late, self.wait = (payload, line, end), min(self.wait * 2, self.LATE_MAX)
                    self.note(f"update seq {self.state['seq']} again in {self.wait:.0f} s: {e}")
                    break
                except Refused as e:
                    self.answered()
                    if self.back is not None:
                        self.go_back(e)
                        continue
                    # The carried app may be gone from the bot: one new app, once.
                    if self.carry is None or self.rebind is None or self.rebound or self.confirmed:
                        raise
                    self.rebound = True
                    self.note("the first update was refused: a new app")
                    self.rebind()
                    continue        # its place is 0: it gets the session from its start
            except (DoorClosed, Refused) as e:
                if not self.closed:     # a bind that failed has closed already
                    self.close(e)
                raise DoorClosed(self.closed)
            sent = True
            self.state["apps"][str(self.state["msg_id"])] = {"place": end}
            self.state["told"] = (payload.get("doing") or {}).get("now")
            self.save()
            self.note(f"update seq {self.state['seq']}: {len(payload['events'])} events")
        self.last_flush = self.clock()

    def next_update(self):
        """-> the next update to this app, its summary line, and the place after it."""
        events, end = self.next_events()
        payload = {"kind": "events-state", "v": 1, "seq": None,    # update() gives it
                   "title": self.title, "events": events}
        # The ring's number rides the kept update too, when known: the
        # live channel reaches only a page that is open and joined, and
        # the user's first open drew an empty ring.
        if (self.window is not None and self.pct is None
                and self.clock() - self.pct_at >= self.WINDOW_S):
            self.pct, self.pct_at = self.window(), self.clock()
        # An app gives the number the hour of the newest event, or else the hour it
        # came: with no event an older number would hide a newer one.
        if self.pct is not None and events:
            payload["context_pct"] = self.pct
        doing = self.doing()
        if doing is not None:
            payload["doing"] = doing
        return payload, self.summary_line(events) if events else "", end

    # -- what it is doing

    def now(self):
        """"working", "ready" or "ended"; None while the log has not said."""
        if self.over:
            return "ended"
        return {None: None, True: "working", False: "ready"}[self.state["turn"]]

    def doing(self):
        """The line under its name: what it does now, with its ask's title."""
        now = self.now()
        if now is None:
            return None
        so = {"now": now, "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.wall()))}
        if now != "working":
            return so
        if self.ask is not None and self.clock() - self.title_at >= self.ASK_S:
            self.title_now, self.title_at = title_line(self.ask()), self.clock()
        return {**so, **({"ask": self.title_now} if self.title_now else {})}

    def untold(self):
        """Whether the app has stood for REST_S on what is no longer so, with no
        event on its way to carry the news. An app that this session has sent
        nothing yet hears of it with the first event."""
        now = self.now()
        if (now is None or now == self.state["told"] or self.pending or self.behind()
                or not self.app()["place"]):
            self.untold_since = None
            return False
        if self.untold_since is None:
            self.untold_since = self.clock()
        return self.over or self.clock() - self.untold_since >= self.REST_S

    # -- the move

    def opened(self):
        """The (message, second) he opened last in this chat, from the bot's
        file, or None. The file is read only when it has changed."""
        try:
            st = os.stat(self.open_path)
            seen = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            seen = None
        if seen != self.open_seen:
            chats = _json_v1(self.open_path).get("open") if seen else None
            self.open_seen, self.open_chats = seen, chats if isinstance(chats, dict) else {}
        last = self.open_chats.get(str(self.state["chat_id"]))
        if not isinstance(last, dict) or not number(last.get("msg")) or not number(last.get("at")):
            return None
        return last["msg"], last["at"]

    def look(self):
        """Move to the app he has open, when it is another that may be written
        in. -> whether it moved."""
        if self.carry is None:
            return False
        opening = self.opened()
        if opening is None:
            return False
        msg_id, at = opening
        if (msg_id == self.state["msg_id"] or at <= self.sent_at
                or list(opening) == self.state.get("refused")
                or self.counts.get(str(msg_id), 0) >= CARRY_LIMIT
                or msg_id == self.carry.newer()):       # last: it reads a file
            return False
        self.move(opening)
        return True

    def move(self, opening):
        """OPENING is the one look() decided on: he may open another meanwhile,
        and a refusal must not be written down against that one."""
        msg_id, _at = opening
        old, page = self.state["msg_id"], self.state["page"]
        if self.back is None:       # else that one took no update yet: back is where one was taken
            self.back = {"msg_id": old, "page": page}
        elif self.back["msg_id"] == msg_id:
            self.back = None
        if self.back is not None:
            self.back["opening"] = opening
        there = self.state["apps"].setdefault(str(msg_id), {"place": 0})
        if there["place"] == 0:
            there["moved"] = True       # its session event says so; gone with the first update taken
        self.write_in(msg_id, None)
        self.note(f"moved: msg {old} to msg {msg_id}, he has it open")
        self.last_flush = float("-inf")     # its first update goes in this pass

    def go_back(self, why):
        """The app he opened refused its first update: on in the one before."""
        back, self.back, gone = self.back, None, self.state["msg_id"]
        self.state["refused"] = list(back["opening"])
        self.note(f"msg {gone} refused the move, back to msg {back['msg_id']}: {why}")
        self.write_in(back["msg_id"], back["page"])

    def write_in(self, msg_id, page):
        """Turn to another app, his live words with it."""
        self.words(False)
        self.turn_to(msg_id)
        self.state["page"] = page
        self.save()
        self.words(True)
        self.live_sent, self.last_live = None, float("-inf")    # said again at once

    # -- live state

    def working_line(self):
        if self.last_type not in ("step", "prompt", "heard"):
            return None
        try:
            if self.wall() - os.path.getmtime(self.log_path) >= self.WORKING_S:
                return None
        except OSError:
            return None
        return self.last_label if self.last_type == "step" and self.last_label else "Thinking"

    def live(self):
        now = self.clock()
        if now - self.last_live < self.LIVE_GAP:
            return
        line = self.working_line()
        if self.window is not None and line is not None and now - self.pct_at >= self.WINDOW_S:
            self.pct, self.pct_at = self.window(), now
        state = {"kind": "live-state", "v": 1, "live": line, "context_pct": self.pct}
        beat = line is not None and now - self.last_live >= self.LIVE_BEAT
        if state == self.live_sent and not beat:
            return
        try:
            self.door()
            started = self.sender.realtime(self.state["msg_id"], state)
        except Refused as e:        # realtime is best effort: say so, go on
            self.note(f"live not sent: {e}")
            started = True
        except DoorClosed as e:
            self.close(e)
            raise
        if started:
            self.live_sent, self.last_live = state, now

    # -- one pass

    def tick(self):
        if self.closed:
            raise DoorClosed(self.closed)
        if self.state["msg_id"] is None:
            raise DoorClosed("no app is bound yet")
        now = self.clock()
        if now - self.door_at >= self.DOOR_S:
            # the bot streams his words by itself: an idle view must see a changed key too
            self.door_at = now
            try:
                self.door()
            except DoorClosed as e:
                self.close(e)
                raise
        self.look()
        self.read()
        turned = self.live_sent is None     # to an app: what goes on now first, then what it has not had
        if turned:
            self.live()
        now = self.clock()
        # behind: in a replay, or lines kept by a run that stopped before the
        # send. What is new goes with them, and waits for no other company.
        waited = self.pending and now - self.pending_since >= self.FIRST_WAIT
        if (waited or self.behind() or self.late or self.untold()) and now - self.last_flush >= self.wait:
            self.flush()
        elif not self.pending and self.pos != self.state["offset"] and now - self.last_save >= self.SAVE_S:
            self.state["offset"] = self.pos
            self.state["first_prompt_seen"] = self.gate.first_prompt_seen
            self.state["skipped"] += self.pending_skipped
            self.pending_skipped = 0
            self.save()
        if not turned:
            self.live()

    def finish(self):
        """At the end: what is read goes out now, with no wait and no GAP, and
        that the session is over: the next session waits CARRY_WAIT_S for the
        seat, and cannot send this.
        A bot that gives no answer is asked once. The tool is stopped before it
        takes the job back, so the bot has it still, for when it gets to it."""
        self.sender.timeout = LAST_WORD_S
        self.read()
        self.over, asked = True, False
        while (self.pending or self.behind() or self.untold()) and not self.closed and not asked:
            self.flush()
            asked = self.unheard = self.late is not None


# ---- the app ---------------------------------------------------------------

def build_app(out_path, title, page=None):
    """The .xdc: the page and a manifest named for this session."""
    page = page or str(apps.app_dir("session-view") / "index.html")
    name = "Session view: " + scrub(str(title))[:60]
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(page, "index.html")
        # ensure_ascii off: it writes an emoji as two \\u halves, which TOML refuses.
        # TOML also refuses a raw DEL, and no file can hold half an emoji.
        name = name.replace("\x7f", "").encode("utf-8", "replace").decode("utf-8")
        z.writestr("manifest.toml", "name = " + json.dumps(name, ensure_ascii=False) + "\n")
    return out_path


# ---- the command -----------------------------------------------------------

def context_pct(session):
    """The real window, from the session's own tool: its pct, or None."""
    def ask():
        try:
            r = subprocess.run(["session", "context", "--json", session],
                               capture_output=True, text=True, timeout=10, check=False)
            pct = json.loads(r.stdout).get("pct")
            return int(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) else None
        except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
            return None
    return ask


TITLE_MAX = 120


def title_line(title):
    """An ask's title as one line of plain text, or None. Somebody wrote it: it
    is scrubbed, and no line end or control mark of its goes on."""
    if not isinstance(title, str):
        return None
    # the joiners are no print to Python, and hold an emoji's parts together
    line = " ".join("".join(c if c.isprintable() or c in "\u200c\u200d" else " " for c in title).split())
    line = scrub(line)
    return (line[:TITLE_MAX] + "..." if len(line) > TITLE_MAX else line) or None


def ask_title(session):
    """The title of the ask this session holds, from its tmux pane, where atom's
    worktag hangs it; None with no tmux, no worktag, or no answer."""
    where = []      # the pane, once `session list` has named it

    def out(*argv):
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return ""
        return r.stdout if r.returncode == 0 else ""

    def ask():
        if not where:
            try:
                rows = [r for r in json.loads(out("session", "list", "--json")) if r["session_id"] == session]
                where.extend((rows[0]["tmux_socket"], rows[0]["tmux_pane"]))
            except (ValueError, KeyError, IndexError, TypeError):
                return None
        if not all(isinstance(w, str) and w for w in where):
            return None
        flag = "-S" if "/" in where[0] else "-L"        # a realm's server has a path
        return out("tmux", flag, where[0], "show-options", "-p", "-v", "-t", where[1], "@ask_title")
    return ask


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def open_carried(fol, c, a, note):
    """The seat's app, its lock held: carry on in it, or send a new one."""
    kept = c.read()
    try:
        key = owner_line(a.channels_file, a.channel)[1]
    except DoorClosed:
        key = None
    path = os.path.join(a.state, "session-view.xdc")
    text = f"Session view: {scrub(a.name)[:60]}. Live while I work."

    def rebind():
        # The live words move too. The old app's feed would not end by itself:
        # it hangs on the seat's lock, which this session and the next ones hold.
        fol.words(False)
        fol.fresh(build_app(path, a.name), text)
        fol.words(True)

    why = fresh_reason(kept, a.channel, key, page_sum(), c.newer(), new=a.new)
    if number(kept.get("seq")):     # the seat's highest, whatever app it went to: also when a hand broke the rest
        fol.state["seq"] = kept["seq"]
    if whole(kept):
        fol.inherit(kept)
    if why is None:
        fol.adopt(kept)
        fol.rebind = rebind     # only here: the bot can have lost an old message, not one sent a moment ago
        note(f"carried on: msg {fol.state['msg_id']}, seq {fol.state['seq']}")
        return
    note(f"a new app: {why}")
    fol.turn_to(None)
    old = kept.get("msg_id")
    if number(old):
        # The app left behind may still hold a live feed, when its last session
        # was killed: that feed hangs on the seat's lock, which this session
        # holds now, so the bot would never end it, and it holds two at most.
        try:
            fol.sender.feed(old, False)
        except Refused as e:
            note(f"the old app's live words may still be on: {e}")
    fol.bind(build_app(path, a.name), text)
    c.clear_newer()     # after the bind: a bind that fails leaves the note for the next session


def disown(fol):
    """The seat's view is another session's now. When this session once held
    it, its state names the seat's app: two would write there, so forget it."""
    if "page" in fol.state:         # only a run with a carry writes it
        fol.state.update(key=None, chat_id=None, msg_id=None)
        del fol.state["page"]


def follow(a):
    os.makedirs(a.state, exist_ok=True)
    pid_path = os.path.join(a.state, "follower.pid")
    try:
        with open(pid_path) as f:
            old = int(f.read().split()[0])
        if old != os.getpid() and alive(old):
            print(f"follower: another follower runs for this session (pid {old})", file=sys.stderr)
            return 2
    except (OSError, ValueError, IndexError):
        pass
    with open(pid_path, "w") as f:
        f.write(f"{os.getpid()}\n")
    log_path = os.path.join(a.state, "follower.log")

    def note(line):
        with open(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")

    c = Carry(a.carry) if a.carry else None
    held = c is not None and c.take()
    if c is not None and not held:
        note("the seat's view is held by another session: an app of my own")
    fol = Follower(a.log, a.state, DcSender(), a.channels_file, a.channel, a.title,
                   window=context_pct(a.session) if a.session else None, note=note,
                   ask=ask_title(a.session) if a.session else None,
                   said=(a.session, HEARD_DIR) if a.session else None, carry=c if held else None)
    if not held:        # with no --carry too: a run without it must not write on in the seat's app
        disown(fol)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append("term"))
    signal.signal(signal.SIGINT, lambda *_: stop.append("int"))
    code = 0
    try:
        if held:
            open_carried(fol, c, a, note)
        elif fol.state["msg_id"] is None:
            app = build_app(os.path.join(a.state, "session-view.xdc"), a.title)
            msg_id = fol.bind(app, f"Session view: {fol.title}. Live while I work.")
            if c is not None:
                try:
                    c.note_newer(msg_id)
                except OSError as e:    # a folder that cannot be written: this view goes on
                    note(f"{NEWER_FILE} not written ({e.__class__.__name__})")
        if not fol.look():      # a move has taken them already
            fol.words(True)
        note(f"following from offset {fol.pos}, seq {fol.state['seq']}")
        while not stop:
            fol.tick()
            if a.pid and not alive(a.pid):
                note(f"the session's process {a.pid} is gone")
                break
            time.sleep(fol.POLL)
        fol.finish()
    except DoorClosed as e:
        print(f"follower: closed: {e}", file=sys.stderr)
        code = 3
    finally:
        fol.words(False)
        note(f"stopped ({'door closed' if code else 'clean'}), seq {fol.state['seq']}, "
             f"skipped {fol.state['skipped']}")
        try:
            os.unlink(pid_path)
        except OSError:
            pass
        if c is not None:
            c.release()
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("log")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent; send nothing")
    ap.add_argument("--follow", action="store_true", help="tail the log and feed the app")
    ap.add_argument("--state", help="the session's own folder for the follower's state")
    ap.add_argument("--channel", help="the channels NAME of the owner's own chat")
    ap.add_argument("--channels-file", help="the bot's channels list")
    ap.add_argument("--title", help="what the app is named for: the seat and when it started")
    ap.add_argument("--session", help="the session id, for the context ring and its spoken lines")
    ap.add_argument("--pid", type=int, help="stop when this process is gone")
    ap.add_argument("--carry", metavar="DIR", help="the seat's folder for this channel: write on in its last app")
    ap.add_argument("--name", help="the seat's name, which a carried app is named for")
    ap.add_argument("--new", action="store_true", help="with --carry: send a new app all the same")
    a = ap.parse_args(argv)
    if a.carry and not a.name:
        ap.error("--carry needs --name")
    if (a.name or a.new) and not a.carry:
        ap.error("--name and --new need --carry")
    if a.follow:
        missing = [n for n in ("state", "channel", "channels_file", "title") if not getattr(a, n)]
        if missing or a.dry_run:
            ap.error("--follow needs --state, --channel, --channels-file and --title, and no --dry-run")
        return follow(a)
    json.dump(payloads_of(a.log), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
