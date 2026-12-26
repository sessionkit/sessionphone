"""The bot's webxdc app registry: which app's updates go to which box.

DC_XDC_APPS names one TOML file of [app.NAME] tables. Unset, there is no
registry, and the bot never asks core which app an instance is. A row names
exactly one sink: `mail = BOX` (the bot's own mail, To the row's box, from the
bot's chat seat) or `file = PATH` (one line per update in PATH, capped at
`max_bytes`, FILE_MAX_BYTES when unset).

A file row is refused as that row, and the other rows load, when its file:
has a NUL byte; cannot be looked at (lstat fails other than not there);
is a symlink or not a regular file; is owned by another uid; is a reserved
file or DC_XDC_APPS's own; or is another row's file, two names that differ
only in case, or in how an accented letter is spelt (composed or decomposed),
or that reach one file through a symlinked folder, counting as one file on
every disk. Registry.rows() never
raises: a load that raises anything is a refusal of the whole file.

Standard library only; this module imports nothing from sessionphone.
"""
import collections
import dataclasses
import os
import pathlib
import re
import stat
import time
import tomllib
import unicodedata

BOX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")   # a plain local box: no +, no @, no space
KEYS = ("mail", "file", "match", "max_bytes")
FILE_MAX_BYTES = 8 * 1024 * 1024   # a file row's cap when max_bytes is unset
INSTANCES_MAX = 512
STAT_EVERY_S = 1.0
BOX_EVERY_S = 60.0      # a row's missing box is looked for again at most this often
SAID_MAX = 16           # refusal reasons kept (and so logged) before the slow rule applies
SAID_SLOW_S = 60.0      # at SAID_MAX, a new reason is logged at most this often (the oldest is dropped)


@dataclasses.dataclass(frozen=True)
class Row:
    name: str
    mail: str | None        # None for a file row
    match: tuple = ()       # ((key, value), ...); () means every update
    file: pathlib.Path | None = None    # a file row's file; None for a mail row
    max_bytes: int = FILE_MAX_BYTES     # a file row's cap


class Refused(Exception):
    """The whole registry is refused; str() is the reason in words."""


def private_problem(st, getuid=os.getuid):
    """Why a file with os.stat_result ST may not be trusted as the owner's registry, else None."""
    if st.st_uid != getuid():
        return f"owned by uid {st.st_uid}, not {getuid()}"
    if st.st_mode & 0o022:
        return f"mode {st.st_mode & 0o7777:o} lets group or other write it"
    return None


def _cannot(e):
    return Refused(f"cannot read it ({e.__class__.__name__}: {e.strerror or e})")


def _abs_same(a, b) -> bool:
    return os.path.abspath(a) == os.path.abspath(b)


def file_look(fpath) -> str | None:
    """Why the file at FPATH may not be a row's file, else None. One lstat:
    not there yet (FileNotFoundError, NotADirectoryError) is None; any other
    OSError says it cannot be looked at."""
    try:
        st = os.lstat(fpath)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        return f"cannot be looked at ({e.__class__.__name__}: {e.strerror or e})"
    if stat.S_ISLNK(st.st_mode):
        return "is a symlink"
    if not stat.S_ISREG(st.st_mode):
        return "is not a regular file"
    if st.st_uid != os.geteuid():
        return f"is owned by uid {st.st_uid}, not {os.geteuid()}"
    return None


def folded(p) -> str:
    """P as one comparable name: its folder resolved through symlinks (a file
    not there keeps its name), then casefolded and decomposed, so names a disk
    may count as one file come out equal. Never raises for a path abspath takes."""
    try:
        s = os.path.realpath(p)
    except (OSError, ValueError):
        s = os.path.abspath(p)
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", s).casefold())


def one_file(same, a, b, fa=None, fb=None) -> bool:
    """Do A and B name one file? SAME says so, or their folded() names are
    equal: names that differ only in case, or in how an accented letter is
    spelt (composed or decomposed), or that reach one file through a symlinked
    folder, are one file on some disk, so they are refused on every disk.
    FA and FB are folded(A) and folded(B) when the caller has them already;
    None means make them here."""
    return bool(same(a, b)) or (folded(a) if fa is None else fa) == (folded(b) if fb is None else fb)


def load(path, parse_match, reserved=(), same_file=None):
    """-> ({app name: Row}, [one line per refused row]). Raises Refused for the whole file.

    RESERVED is ((label, pathlib.Path), ...): files no row may name.
    SAME_FILE(a, b) -> bool says whether two paths name one file; None
    compares os.path.abspath. PATH itself is reserved too, as DC_XDC_APPS.

    A file row is refused (that row only) when its file has a NUL byte, when
    file_look() finds it cannot be looked at, a symlink, not a regular file or
    owned by another uid, and when it is a reserved file or another row's
    (one_file(): the same file, or names that differ only in case, in how an
    accented letter is spelt (composed or decomposed), or by a symlinked folder).

    The path is opened once (non-blocking, so a FIFO never hangs it); the file
    judged by fstat is the file parsed, so a swap after the look parses nothing unjudged."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as e:
        raise _cannot(e) from None
    try:
        try:
            st = os.fstat(fd)
        except OSError as e:
            raise _cannot(e) from None
        if not stat.S_ISREG(st.st_mode):
            raise Refused("not a regular file")
        why = private_problem(st)
        if why:
            raise Refused(why)
        try:
            f = os.fdopen(fd, "rb")
        except OSError as e:
            raise _cannot(e) from None
        fd = None                   # f owns it now
        with f:
            try:
                data = tomllib.load(f)
            except OSError as e:
                raise _cannot(e) from None
            except tomllib.TOMLDecodeError as e:
                raise Refused(f"not TOML ({e})") from None
    finally:
        if fd is not None:
            os.close(fd)
    extra = sorted(k for k in data if k != "app")
    if extra:
        raise Refused(f"top-level key{'s' if len(extra) > 1 else ''} {', '.join(extra)}: only [app.NAME] tables")
    apps = data.get("app", {})
    if not isinstance(apps, dict):
        raise Refused("app is not a table")
    same = same_file or _abs_same
    reserved = tuple(reserved) + (("DC_XDC_APPS", pathlib.Path(path)),)
    rows, refused = {}, []
    reserved_folded = [folded(rpath) for _label, rpath in reserved]
    row_folded = {}                 # app name -> folded(its file), made once
    for name, t in apps.items():
        def no(why, name=name):
            refused.append(f"app {name!r} refused: {why}")
        if not isinstance(t, dict):
            no("not a table")
            continue
        unknown = sorted(k for k in t if k not in KEYS)
        if unknown:
            no(f"unknown key{'s' if len(unknown) > 1 else ''} {', '.join(unknown)} (a row has only {', '.join(KEYS)})")
            continue
        mail, file = t.get("mail"), t.get("file")
        if mail is None and file is None:
            no("no mail and no file (a row names exactly one: mail = BOX or file = PATH)")
            continue
        if mail is not None and file is not None:
            no("both mail and file (a row names exactly one)")
            continue
        if mail is not None:
            if not isinstance(mail, str) or not BOX.match(mail):
                no(f"mail {mail!r} is not a plain local box (no +, @ or space)")
                continue
            if "max_bytes" in t:
                no("max_bytes on a mail row (only a file row has a cap)")
                continue
            max_bytes, fpath = FILE_MAX_BYTES, None
        else:
            if not isinstance(file, str) or not file:
                no(f"file {file!r} is not a path")
                continue
            if "\0" in file:
                no("file has a NUL byte")
                continue
            fpath = pathlib.Path(os.path.expanduser(file))
            if not fpath.is_absolute():
                no(f"file {file!r} is not an absolute path")
                continue
            why = file_look(fpath)      # said here; xdc_append's fstat is the guard
            if why is not None:
                no(f"file {str(fpath)!r} {why}")
                continue
            max_bytes = t.get("max_bytes", FILE_MAX_BYTES)
            if type(max_bytes) is not int or max_bytes < 1:
                no(f"max_bytes {max_bytes!r} is not an int of 1 or more")
                continue
            ffold = folded(fpath)
            clash = next((label for (label, rpath), rf in zip(reserved, reserved_folded)
                          if one_file(same, fpath, rpath, ffold, rf)), None)
            if clash is not None:
                no(f"file {str(fpath)!r} is {clash}'s file")
                continue
            clash = next((r.name for r in rows.values()
                          if r.file is not None
                          and one_file(same, fpath, r.file, ffold, row_folded[r.name])), None)
            if clash is not None:
                no(f"file {str(fpath)!r} is app {clash!r}'s file")
                continue
        match = t.get("match", "")
        if not isinstance(match, str):
            no(f"match is not a string ({type(match).__name__})")
            continue
        pairs, bad = parse_match(match)
        if bad:
            no(f"match item {bad[0]!r} is not key=value")
            continue
        rows[name] = Row(name, mail, tuple(tuple(p) for p in pairs), fpath, max_bytes)
        if fpath is not None:
            row_folded[name] = ffold
    return rows, refused


class Registry:
    """The rows of the last good load of PATH, looked at again at most once per STAT_EVERY_S."""

    def __init__(self, path, log, parse_match, clock=time.monotonic, has_box=None,
                 reserved=(), same_file=None):
        self.path, self.log, self.parse_match, self.clock = path, log, parse_match, clock
        self.reserved, self.same_file = tuple(reserved), same_file
        self.has_box = has_box      # name -> bool: False only when the box is known missing
        self._missing: dict = {}    # box -> clock at the last look that found it missing
        self._rows: dict = {}
        self._good = False
        self._sig = None            # (st_mtime_ns, st_size) at the last look
        self._looked = None         # clock at the last look
        self._said: dict = {}       # refusal reasons logged since the last good load (an ordered set)
        self._said_at = None        # clock at the last reason logged

    def _refuse(self, why):
        if why in self._said:
            return
        if len(self._said) >= SAID_MAX:
            now = self.clock()
            if now - self._said_at < SAID_SLOW_S:
                return
            del self._said[next(iter(self._said))]
        self._said[why] = None
        self._said_at = self.clock()
        tail = "the last good registry stays" if self._good else "no app is registered"
        self.log(f"webxdc apps: {self.path} REFUSED: {why}; {tail}")

    def rows(self) -> dict:
        if self.path is None:
            return {}
        now = self.clock()
        if self._looked is not None and now - self._looked < STAT_EVERY_S:
            return self._rows
        self._looked = now
        try:
            st = os.stat(self.path)
        except OSError as e:
            self._sig = None
            self._refuse(f"cannot read it ({e.__class__.__name__}: {e.strerror or e})")
            return self._rows
        sig = (st.st_mtime_ns, st.st_size)
        if sig == self._sig:
            return self._rows
        self._sig = sig
        try:
            rows, refused = load(self.path, self.parse_match, self.reserved, self.same_file)
        except Refused as e:
            self._sig = None        # a chmod moves no mtime: look again next time
            self._refuse(str(e))
            return self._rows
        except Exception as e:  # noqa: BLE001 - rows() never raises: a load that fails is a refusal
            self._sig = None
            self._refuse(f"could not be loaded ({e.__class__.__name__}: {e})")
            return self._rows
        self._rows, self._good, self._said, self._said_at = rows, True, {}, None
        self.log(f"webxdc apps: {len(rows)} registered from {self.path}: {', '.join(sorted(rows))}")
        for line in refused:
            self.log(f"webxdc apps: {line}")
        self._look_for_boxes(rows)
        return self._rows

    def _box_there(self, name) -> bool:
        try:
            return self.has_box(name) is not False
        except Exception:  # noqa: BLE001 - a question that fails is no answer: never drop on a guess
            return True

    def _look_for_boxes(self, rows) -> None:
        """At a good load: each row's box asked once; a missing one logged per row."""
        self._missing = {}
        if self.has_box is None:
            return
        now, there = self.clock(), {}
        for row in rows.values():
            if row.mail is None:    # a file row has no box
                continue
            if row.mail not in there:
                there[row.mail] = self._box_there(row.mail)
                if not there[row.mail]:
                    self._missing[row.mail] = now
            if not there[row.mail]:
                self.log(f"webxdc apps: app {row.name!r}: no box {row.mail!r} on this host; its "
                         f"updates are dropped until there is one (looked for again each minute)")

    def box_missing(self, row) -> bool:
        """Is ROW's box known to be missing? A missing box is looked for again
        at most once per BOX_EVERY_S; once there, it is not asked again until the next load."""
        if self.has_box is None or row.mail is None or row.mail not in self._missing:
            return False
        now = self.clock()
        if now - self._missing[row.mail] < BOX_EVERY_S:
            return True
        if not self._box_there(row.mail):
            self._missing[row.mail] = now
            return True
        del self._missing[row.mail]
        self.log(f"webxdc apps: box {row.mail!r} is there now: app {row.name!r} is mailed again")
        return False

    def row(self, name):
        return self.rows().get(name)


class Instances:
    """What core said of each instance: msg id -> (name, ours). At cap, the oldest put goes."""

    def __init__(self, cap=INSTANCES_MAX):
        self.cap = cap
        self._d: collections.OrderedDict = collections.OrderedDict()

    def get(self, mid):
        return self._d.get(mid)

    def put(self, mid, name, ours) -> None:
        self._d.pop(mid, None)
        self._d[mid] = (name, ours)
        while len(self._d) > self.cap:
            self._d.popitem(last=False)

    def forget(self, mid) -> None:
        self._d.pop(mid, None)

    def __len__(self):
        return len(self._d)
