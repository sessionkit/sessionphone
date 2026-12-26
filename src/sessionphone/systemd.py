"""The resident bot as this user's systemd unit: a Linux host's launchd.

service.job() says what runs: program, environment, folder, log. On a Mac
service.py writes that dictionary as a plist and asks launchctl; on a Linux
whose user has systemd it writes it here, as a unit (unit_text), and asks
`systemctl --user`. read_unit is the way back, for every reader that asks an
installed job for its environment.

The unit runs while the person is logged in, as the launchd job does.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

# A bot that ends is started again after this long, for ever. Fixed, not growing
# (RestartSteps): systemd never takes its count of restarts back, so a bot that
# lost its network five times in a year would wait the longest each time after.
RESTART_S = 5
# launchd's own grace between SIGTERM and SIGKILL. systemd's default is 90 s,
# and `systemctl stop` waits for all of it.
STOP_S = 20
# systemd starts no program with one of these in its path
UNSAFE = "\"'\\"


class BadPath(ValueError):
    """A path in the job that a unit cannot carry: exit 2, naming it."""


class NotStopped(RuntimeError):
    """The unit still runs after its stop: exit 1. Its file is kept."""


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, check=False)


def missing() -> str:
    """Why this host cannot keep the bot running by systemd, "" when it can."""
    if not sys.platform.startswith("linux") or shutil.which("systemctl") is None:
        return "there is no launchd and no systemd here to keep the bot running"
    r = _systemctl("show-environment")
    if r.returncode == 0:
        return ""
    return f"systemd does not answer for this user ({_why(r)})"


def _why(r: subprocess.CompletedProcess) -> str:
    said = (r.stderr or r.stdout or "").strip()
    return said.splitlines()[0].rstrip(".") if said else f"exit {r.returncode}"


def unit(label: str) -> str:
    return f"{label}.service"


def unit_path(label: str) -> pathlib.Path:
    """The unit's file, where the user's systemd looks for it."""
    base = os.environ.get("XDG_CONFIG_HOME") or ""
    config = pathlib.Path(base) if os.path.isabs(base) else pathlib.Path.home() / ".config"
    return config / "systemd" / "user" / unit(label)


# ---- the job as a unit, and back --------------------------------------------
# systemd reads each key its own way (tried on systemd 255):
# - every value: %% is a percent sign, a lone % starts a specifier
# - ExecStart and Environment: words, quoted, with C's escapes inside
# - an ExecStart argument, never the program itself: $$ is a dollar
# - WorkingDirectory and StandardOutput: the rest of the line as it is, so a
#   quote there would be part of the path

def _word(s: str) -> str:
    out = "".join("\\" + c if c in '"\\' else f"\\x{ord(c):02x}" if ord(c) < 32 or ord(c) == 127 else c
                  for c in s)
    return '"' + out.replace("%", "%%") + '"'


def _path(s: str) -> str:
    if s != s.strip() or not s.isprintable() or set(s) & set(UNSAFE):
        raise BadPath(f"systemd cannot use the path {s!r}: it has a quote, a backslash, or a space at "
                      "an end. Use a folder without one, or run the bot with `sessionphone bot run`.")
    return s.replace("%", "%%")


def unit_text(job: dict) -> str:
    """JOB (service.job's dictionary) as the text of a unit. Raises BadPath."""
    program, *args = job["ProgramArguments"]
    lines = [
        "[Unit]",
        f"Description={job['Label']}",
        "StartLimitIntervalSec=0",      # never give up, however often it ends
        "",
        "[Service]",
        "Type=exec",                    # a program that is not there fails the start itself
        " ".join([f'ExecStart="{_path(program)}"', *(_word(a).replace("$", "$$") for a in args)]),
        f"WorkingDirectory={_path(job['WorkingDirectory'])}",
        *(f"Environment={_word(f'{k}={v}')}" for k, v in job["EnvironmentVariables"].items()),
        "Restart=always",
        f"RestartSec={RESTART_S}",
        "KillMode=mixed",               # SIGTERM to the bot alone: it hangs up by its rpc-server
        f"TimeoutStopSec={STOP_S}",
        f"StandardOutput=append:{_path(job['StandardOutPath'])}",
        f"StandardError=append:{_path(job['StandardErrorPath'])}",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


_WORDS = re.compile(r'"((?:[^"\\]|\\.)*)"|(\S+)')
_ESCAPE = re.compile(r"\\(?:x([0-9a-f]{2})|(.))")


def _words(value: str) -> list[str]:
    def plain(m: re.Match) -> str:
        if m[1] is None:
            return m[2]
        return _ESCAPE.sub(lambda e: chr(int(e[1], 16)) if e[1] else e[2], m[1])
    return [plain(m).replace("%%", "%") for m in _WORDS.finditer(value)]


def read_unit(text: str) -> dict:
    """What unit_text wrote, as the keys of service.job() that readers ask for.
    A key the text has not is not in the answer."""
    out: dict = {}
    env: dict[str, str] = {}
    for line in text.splitlines():
        key, eq, value = line.partition("=")
        if not eq:
            continue
        if key == "ExecStart":
            program, *args = _words(value) or [""]
            out["ProgramArguments"] = [program, *(a.replace("$$", "$") for a in args)]
        elif key == "WorkingDirectory":
            out[key] = value.replace("%%", "%")
        elif key == "Environment":
            env.update(w.split("=", 1) for w in _words(value) if "=" in w)
            out["EnvironmentVariables"] = env
        elif key in ("StandardOutput", "StandardError"):
            name = {"StandardOutput": "StandardOutPath", "StandardError": "StandardErrorPath"}[key]
            out[name] = value.removeprefix("append:").replace("%%", "%")
    return out


# ---- the unit in systemd ------------------------------------------------------

def shown(name: str) -> dict:
    """{loaded, pid, last_exit} of the unit NAME. Loaded: systemd runs it, or
    waits to start it again. A unit nobody wrote, or a stopped one, is not."""
    r = _systemctl("show", name, "-p", "ActiveState", "-p", "MainPID", "-p", "ExecMainStatus")
    said = dict(ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)
    loaded = r.returncode == 0 and said.get("ActiveState", "inactive") not in ("inactive", "failed")
    pid = int(said.get("MainPID") or 0) if loaded else 0
    return {"loaded": loaded, "pid": pid or None,
            "last_exit": said.get("ExecMainStatus") if loaded and not pid else None}


def start(name: str) -> str:
    """Have systemd read the unit NAME again, start it now and at each login.
    -> "" when it did, else its reason."""
    for args in (("daemon-reload",), ("enable", name), ("restart", name)):
        r = _systemctl(*args)
        if r.returncode:
            return f"systemctl --user {' '.join(args)}: {_why(r)}"
    return ""


def stop(name: str) -> bool:
    """Stop the unit NAME, now and for the next login. -> was it loaded?
    Raises NotStopped when it still is."""
    was = shown(name)["loaded"]
    r = _systemctl("stop", name)        # alone: disable --now stops none whose file is gone
    _systemctl("disable", name)
    _systemctl("reset-failed", name)    # one that ended badly stays listed otherwise
    if shown(name)["loaded"]:
        raise NotStopped(f"{name} still runs: systemctl --user stop said {_why(r)}. Its unit is kept; try again.")
    return was


def forget() -> None:
    """A unit's file is gone: have systemd see it."""
    _systemctl("daemon-reload")
