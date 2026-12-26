"""His signed answer to a request, checked against our own copy of the request.

A signed mail (an atom) goes to a chat as a file: `dc-send-file CHAT x.eml`. The
app draws it, the person signs it with his face, and an `approval` mail comes
back as a file: `Signs:` names the request, `Signature:` is his.

DC_APPROVAL_CHECK names the program that judges it. Unset, nothing here runs.
It is run as `PROGRAM approval REQUEST ANSWER`, two paths, and it answers with an
exit code and one line that agree: 0 and `yes: WHY`, 1 and `no: WHY`, or 2 and
`unchecked: WHY`. Anything else, a time-out too, is "not checked", never a yes.

What this module holds the line on:
- The request is OUR copy, kept when we sent it, never one that came in.
- An approval counts in the chat the request went to and nowhere else: a copy
  is filed under its chat.
- The bytes are read once. The check reads the copy, not the file in the chat.
- It STARTS NOTHING. A yes is words in the chat and a header on the mail.

And his phone's key (`Keys`), so that his first yes is not a no: the app sends its
key as a message, `PROGRAM key FILE` says if it counts, and a yes is a tick on that
message. The tick is a hint for his screen. No verdict looks at it.

Standard library only; this module imports nothing from sessionphone.
"""
import dataclasses
import email
import email.policy
import hashlib
import json
import os
import pathlib
import re
import shlex
import stat
import subprocess
import tempfile
import threading
import time

MAX_BYTES = 64 * 1024       # a request and an approval are a page of text
KEEP_S = 30 * 24 * 3600     # a request older than this is forgotten
CHECK_S = 20.0              # on the event thread, as a voice note's transcription is
SAID_MAX = 300
SINGLE = ("Single", 100)    # a 1:1 chat's chat_type, as bridge/demo.py reads it
TICK = "\u2705"             # what the app looks for on the key's message, and nothing else
# One OpenSSH public key: its kind, base64 that opens with a length, and a name or none.
KEY = re.compile(r"[a-z][a-z0-9@.-]{0,63} AAAA[A-Za-z0-9+/]{36,8192}={0,2}(?: [^\n]{1,100})?")
KEY_LINES = 4               # more is no phone's key
KEYS_WAITING = 2            # in one chat; a third drops the oldest
KEY_KEEP_S = 7 * 24 * 3600  # how long a key that does not count is asked about
KEY_SOON_S, KEY_LATER_S = 60.0, 600.0   # between two asks: in its first hour, and after it
HIDDEN = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]+")


@dataclasses.dataclass(frozen=True)
class Verdict:
    word: str       # "yes", "no" or "unchecked": the mail's X-Delta-Chat-Approval
    why: str        # one line

    def text(self):
        """What the chat is told."""
        if self.word == "yes":
            return f"Checked, and it counts: {self.why}. Nothing was started."
        if self.word == "no":
            return f"It does not count: {self.why}."
        return f"I could not check it: {self.why}. Nothing was started."


def read(path):
    """(bytes, mail) of a regular file of at most MAX_BYTES, else None. Read once."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            data = f.read(MAX_BYTES + 1)
    except (OSError, TypeError, ValueError):
        return None
    if len(data) > MAX_BYTES:
        return None
    return data, email.message_from_bytes(data, policy=email.policy.compat32)


def one(mail, name):
    """The value of a header that is there exactly once, on one line; else ""."""
    got = mail.get_all(name) or []
    return " ".join(str(got[0]).split()) if len(got) == 1 else ""


def line(text):
    """One plain line, short: it goes into a chat."""
    said = " ".join(HIDDEN.sub(" ", text).split()).rstrip(".")
    return said if len(said) <= SAID_MAX else said[:SAID_MAX - 1] + "…"


class Desk:
    """The requests we sent, and the check. FOLDER is the bot's own."""

    def __init__(self, command, folder, run=subprocess.run, now=time.time, env=None):
        """ENV() is the environment the check runs in; None is the bot's own."""
        self.bad = ""
        try:
            self.command = shlex.split(command or "")
            self.command[:1] = [os.path.expanduser(w) for w in self.command[:1]]
        except ValueError as e:         # an open quote: the setting is on, and wrong
            self.command, self.bad = [], f"DC_APPROVAL_CHECK cannot be read: {e}"
        self.on = bool(self.command or self.bad)
        self.folder = pathlib.Path(folder)
        self.run, self.now, self.env = run, now, env or (lambda: None)

    def _copy(self, chat_id, message_id):
        name = hashlib.sha256(message_id.encode()).hexdigest() + ".eml"
        return self.folder / str(int(chat_id)) / name

    def _write(self, path, data):
        for d in (self.folder, path.parent):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent)     # 0600
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise

    def keep(self, path, chat_id):
        """Before a file is sent: keep a signed mail as the request it may be.
        -> the copy, which is then what is sent, or None for any other file."""
        got = read(path) if self.on else None
        if got is None:
            return None
        data, mail = got
        mid, kind = one(mail, "Message-ID"), one(mail, "Type")
        if not mid or not kind or kind.lower() == "approval" or not one(mail, "X-Session-Signature"):
            return None
        copy = self._copy(chat_id, mid)
        self._write(copy, data)
        for old in self.folder.glob("*/*.eml"):
            try:
                if self.now() - old.stat().st_mtime > KEEP_S:
                    old.unlink()
            except OSError:
                pass
        return copy

    def judge(self, path, chat_id, chat_type, encrypted):
        """A file that came in: a Verdict when it is an approval, else None."""
        got = read(path) if self.on and path else None
        if got is None:
            return None
        data, mail = got
        # any Type line that says so: one that says it twice is judged, and refused
        if "approval" not in {str(v).strip().lower() for v in mail.get_all("Type") or []}:
            return None
        if one(mail, "Type").lower() != "approval":
            return Verdict("no", "it names its type more than once")
        if chat_type not in SINGLE:
            return Verdict("no", "an approval counts only in a chat of two")
        if not encrypted:
            return Verdict("no", "it did not come encrypted")
        mid = one(mail, "Signs")
        if not mid:
            return Verdict("no", "it does not name one request")
        copy = self._copy(chat_id, mid)
        if not copy.is_file():
            return Verdict("no", "I sent no such request to this chat")
        if self.bad:
            return Verdict("unchecked", self.bad)
        return self._check(copy, data)

    def asked(self, chat_id):
        """Did we send a request to this chat, that we still hold?"""
        return any((self.folder / str(int(chat_id))).glob("*.eml"))

    def _check(self, request, data):
        return self._ask("approval", data, request)

    def key(self, text):
        """Would an approval signed now with the key in TEXT count, as far as the key goes?"""
        if self.bad:
            return Verdict("unchecked", self.bad)
        return self._ask("key", text.encode())

    def _ask(self, verb, data, *first):
        """The program's answer to VERB, asked of FIRST's paths and of DATA in a file."""
        with tempfile.TemporaryDirectory(prefix="approval-") as d:
            sent = pathlib.Path(d) / f"{verb}.eml"
            sent.write_bytes(data)
            try:
                r = self.run([*self.command, verb, *map(str, first), str(sent)], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=CHECK_S, cwd=d, env=self.env())
            except subprocess.TimeoutExpired:
                return Verdict("unchecked", f"the check gave no answer in {CHECK_S:g} s")
            except OSError as e:
                return Verdict("unchecked", f"the check did not start ({type(e).__name__})")
        said = r.stdout.decode("utf-8", "replace").strip().splitlines()
        word, sep, why = said[0].partition(":") if len(said) == 1 else ("", "", "")
        why = line(why)
        if sep and why and (r.returncode, word) in ((0, "yes"), (1, "no"), (2, "unchecked")):
            return Verdict(word, why)
        return Verdict("unchecked", f"the check gave no clear answer (exit {r.returncode})")


def is_key(text):
    """A message that is a phone's key and nothing else."""
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return 0 < len(lines) <= KEY_LINES and all(KEY.fullmatch(x) for x in lines)


class Keys:
    """The phones' keys that were sent to us, and whether each counts now.

    DESK is the check. `act`, which `loop` is given, is ACT(what, chat, msg, words) and does
    it in the chat: "tick", "untick" or "say". Each key is one file, so a restart goes on where it was.

    A check may take CHECK_S, and the bot hears a ring on its event thread: so the event
    thread and the outbox only note things here, and `loop` asks, one at a time, on a
    thread of its own. In a chat we sent no request to, a key is kept and nothing is run
    or said: else any stranger's key would start a program for a week."""

    def __init__(self, desk, log=lambda text: None, now=time.time):
        self.desk, self.act, self.log, self.now = desk, None, log, now
        self.lock, self.woken = threading.Lock(), threading.Event()
        self.rows = {}      # msg id -> {chat, text, since, next, ticked, told}
        for p in sorted(desk.folder.glob("*/*.key")) if desk.on else ():
            try:
                row = json.loads(p.read_text())
                self.rows[int(p.stem)] = {k: row[k] for k in ("chat", "text", "since", "next", "ticked", "told")}
            except (OSError, ValueError, KeyError, TypeError) as e:
                log(f"KEY {p}: not read ({type(e).__name__})")

    def _path(self, mid, row):
        return self.desk.folder / str(int(row["chat"])) / f"{int(mid)}.key"

    def _keep(self, mid, row):
        self.rows[mid] = row
        self.desk._write(self._path(mid, row), json.dumps(row).encode())

    def _drop(self, mid):
        self._path(mid, self.rows.pop(mid)).unlink(missing_ok=True)

    def took(self, mid, chat_id, chat_type, encrypted, text):
        """A message came in: keep it when it is a key. -> was it one?"""
        if not self.desk.on or not is_key(text) or chat_type not in SINGLE or not encrypted:
            return False
        with self.lock:
            here = [m for m, r in self.rows.items() if r["chat"] == chat_id]
            for m in [m for m in here if self.rows[m]["text"] == text]:
                self._drop(m)       # sent again: the app looks at the new message
            for m in sorted(m for m in here if m in self.rows and not self.rows[m]["ticked"])[:-(KEYS_WAITING - 1)]:
                self._drop(m)
            self._keep(mid, {"chat": chat_id, "text": text, "since": self.now(), "next": 0,
                             "ticked": False, "told": False})
        self.woken.set()
        return True

    def _again(self, chat_id, ticked):
        with self.lock:
            for m, r in list(self.rows.items()):
                if r["chat"] == chat_id and r["ticked"] == ticked:
                    self._keep(m, {**r, "next": 0, "since": self.now()})
        self.woken.set()

    def asked(self, chat_id):
        """A request went out to this chat: a key that waits there is asked about now."""
        self._again(chat_id, ticked=False)

    def doubt(self, chat_id):
        """An answer from this chat did not count. The no does not say which key signed it,
        so each ticked key is asked about again."""
        self._again(chat_id, ticked=True)

    def holds(self, mid):
        """Is this message a key? A reaction of the agent's would wipe the tick."""
        with self.lock:
            return mid in self.rows

    def step(self):
        """Ask about each key that is due. -> seconds to the next one, or None."""
        with self.lock:
            due = [(m, r) for m, r in self.rows.items() if r["next"] is not None and r["next"] <= self.now()]
        for mid, row in due:
            if self.desk.asked(row["chat"]):
                self._one(mid, row, self.desk.key(row["text"]))
            elif row["next"]:       # our request went after its 30 days: it waits for the next one
                with self.lock:
                    if self.rows.get(mid) is row:
                        self._keep(mid, {**row, "next": 0})
        with self.lock:
            ahead = [r["next"] for r in self.rows.values() if r["next"]]
        return max(0.0, min(ahead) - self.now()) if ahead else None

    def _one(self, mid, row, verdict):
        new, now = dict(row), self.now()
        if verdict.word == "yes" and not row["ticked"]:
            new["ticked"] = self._do("tick", mid, row)
        if verdict.word == "no" and row["ticked"]:
            new["ticked"] = not self._do("untick", mid, row)
        if verdict.word == "no" and not row["told"]:
            self._do("say", mid, row, verdict.why[:1].upper() + verdict.why[1:]
                     + ". I'll tick your key when it counts.")
            new["told"] = True
        settled = verdict.word == "yes" and new["ticked"]
        new["next"] = None if settled else now + (KEY_SOON_S if now - row["since"] < 3600 else KEY_LATER_S)
        if (verdict.word, new["ticked"]) != (row.get("was"), row["ticked"]):
            self.log(f"KEY msg {mid} chat {row['chat']}: {verdict.word}: {verdict.why}")
        new["was"] = verdict.word
        late = not settled and now - row["since"] > KEY_KEEP_S
        with self.lock:
            is_now = self.rows.get(mid)
            if is_now is None:
                return              # sent again while we looked: the new message is due
            if is_now is not row:   # asked for while we looked: due again, and what we did in the chat is done
                self._keep(mid, {**is_now, "ticked": new["ticked"], "told": new["told"]})
            elif late and not new["ticked"]:
                self._drop(mid)
            else:                   # a tick we could not judge for a week rests till the next no
                self._keep(mid, {**new, "next": None} if late else new)

    def _do(self, what, mid, row, words=""):
        try:
            self.act(what, row["chat"], mid, words)
            return True
        except Exception as e:  # noqa: BLE001 - the chat may be gone; the next ask tries again
            self.log(f"KEY msg {mid} chat {row['chat']}: no {what} ({type(e).__name__}: {e})")
            return False

    def loop(self, act):
        """The thread's whole life."""
        self.act = act
        while True:
            wait = None
            try:
                wait = self.step()
            except Exception as e:  # noqa: BLE001 - a full disk must not end the asking
                self.log(f"KEYS: {type(e).__name__}: {e}")
                wait = KEY_SOON_S
            self.woken.wait(wait)
            self.woken.clear()
