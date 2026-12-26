"""The launchd job starts the bot through the `sessionphone` entry uv writes,
never through <venv>/libexec/session-phone (PHONE-342).

The old plist's program WAS the libexec link: a hard link procname.named_python
makes, a file uv never wrote. A uv rebuild of the tool folder (`uv tool install
--force`, an install naming another Python, uninstall then install) drops it,
and launchd cannot exec a program that is gone: exit 78 (EX_CONFIG), and
KeepAlive only fails again. bot.py's relink() repairs the link from INSIDE the
bot, behind the file it repairs, so it never ran. Every bot on a host stayed
down until someone looked.

Now the plist runs `sessionphone bot run NAME`; bot run calls named_python(),
which re-makes a missing link, and execs it with the bot's old command line,
so ps, pidfile.py and dc-live see the bot exactly as before.

Fakes only (AGENTS.md): a tmp venv (pyvenv.cfg, bin/python, bin/sessionphone)
stands in for uv's tool folder, a rebuild is the link (or the whole libexec
dir) deleted, and launchd is a function that does what launchd does with
ProgramArguments: exit 78 when the program is not there to exec, else run it.
The exec of the bot is recorded, never made.
"""
import os
import pathlib
import plistlib
import shutil
import sys

import pytest
from click.testing import CliRunner

from sessionphone import media, procname, service
from sessionphone.cli import main as cli
from sessionphone.procname import named_python

NAME = "ada"
EX_CONFIG = 78          # launchd's exit when the job's program cannot be exec'd
BOT = "sessionphone.bridge.bot"


def _exe(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def make_venv(tmp_path: pathlib.Path, real: pathlib.Path | None = None) -> pathlib.Path:
    """uv's tool folder for sessionphone: pyvenv.cfg, bin/python a symlink to
    the base interpreter REAL, bin/sessionphone (the entry uv writes), and the
    libexec link as the old install left it."""
    v = tmp_path / "tools" / "sessionphone"
    real = real or tmp_path / "base" / "bin" / "python3.12"
    _exe(real, "#!/bin/sh\n# a base interpreter\n")
    (v / "bin").mkdir(parents=True)
    (v / "pyvenv.cfg").write_text(f"home = {real.parent}\n")
    (v / "bin" / "python").symlink_to(real)
    _exe(v / "bin" / service.ENTRY, f"#!{v}/bin/python\nfrom sessionphone.cli import main\nmain()\n")
    named_python(python=str(v / "bin" / "python"))
    assert (v / "libexec" / "session-phone").exists()
    return v


@pytest.fixture
def uv_bin(tmp_path, monkeypatch):
    """uv's bin dir, empty: UV_TOOL_BIN_DIR, as uv reads it."""
    d = tmp_path / "uv-bin"
    d.mkdir()
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(d))
    return d


def link_shim(uv_bin: pathlib.Path, v: pathlib.Path) -> pathlib.Path:
    """`uv tool install` links bin/sessionphone into its bin dir."""
    shim = uv_bin / service.ENTRY
    shim.symlink_to(v / "bin" / service.ENTRY)
    return shim


def old_plist(v: pathlib.Path, root: pathlib.Path) -> dict:
    """The job as sessionphone wrote it before PHONE-342: the libexec link as
    its program, the bot module as its argv."""
    j = service.job(NAME, entry="/unused", given={"SESSIONPHONE_ROOT": str(root)})
    j["ProgramArguments"] = [str(v / "libexec" / "session-phone"), "-m", BOT, NAME]
    return j


def new_plist(v: pathlib.Path, root: pathlib.Path) -> dict:
    return service.job(NAME, entry=service.bot_entry(prefix=str(v)), given={"SESSIONPHONE_ROOT": str(root)})


def rebuild(v: pathlib.Path, how: str) -> None:
    """What a uv rebuild does to the link: drops it, or the whole libexec dir."""
    if how == "link":
        (v / "libexec" / "session-phone").unlink()
    else:
        shutil.rmtree(v / "libexec")
    assert not (v / "libexec" / "session-phone").exists()


@pytest.fixture
def boot(monkeypatch):
    """boot(job, venv) -> (exit, the exec it reached or None): launchd starting
    the job. launchd execs ProgramArguments[0]: one that is not there is exit 78. A `sessionphone`
    entry is the CLI, run with the job's argv and environment, in a process
    whose interpreter is the venv's bin/python (the entry's #! line); the
    bot's exec is recorded. Any other program is an interpreter launchd execs
    as the bot itself (the old shape)."""
    monkeypatch.setattr(media, "missing", list)       # the media pack is there

    def start(j: dict, v: pathlib.Path):
        prog, *args = j["ProgramArguments"]
        if not os.access(prog, os.X_OK):
            return EX_CONFIG, None
        if pathlib.Path(prog).name != service.ENTRY:
            return 0, (prog, [prog, *args])
        execd = []
        monkeypatch.setattr(sys, "executable", str(v / "bin" / "python"))
        monkeypatch.setattr(service.os, "execve", lambda p, argv, env: execd.append((p, argv)))
        for k, val in j["EnvironmentVariables"].items():
            monkeypatch.setenv(k, val)
        r = CliRunner().invoke(cli, args)
        assert r.exception is None or isinstance(r.exception, SystemExit), r.output
        start.output, start.marker_at_exec = r.output, os.environ.get(media.JOB_VAR)
        return r.exit_code, (execd[0] if execd else None)
    return start


SHAPES = [
    pytest.param(new_plist, id="bin-entry"),
    # the repro, locally: the old plist's program is the link a rebuild drops
    pytest.param(old_plist, id="old-libexec-plist", marks=pytest.mark.xfail(
        strict=True, reason="the old plist: its program is gone after a uv rebuild, launchd exit 78")),
]


@pytest.mark.parametrize("how", ["link", "libexec-dir"])
@pytest.mark.parametrize("plist", SHAPES)
def test_a_uv_rebuild_that_drops_the_link_still_starts_the_bot(tmp_path, uv_bin, boot, plist, how):
    """The incident: a rebuild drops <venv>/libexec. Started through the
    plist's program, the bot still starts: bot run re-makes the link and execs
    it with the bot's old command line. Against the old plist shape the same
    test is RED (xfail strict): launchd exits 78."""
    v = make_venv(tmp_path)
    link_shim(uv_bin, v)
    j = plistlib.loads(plistlib.dumps(plist(v, tmp_path / "root")))   # as launchd reads it back
    rebuild(v, how)
    rc, execd = boot(j, v)
    assert rc == 0, f"launchd exit {rc}"
    link = v / "libexec" / "session-phone"
    assert execd == (str(link), [str(link), "-m", BOT, NAME])
    assert os.path.samefile(link, v / "bin" / "python"), "the link is the venv's interpreter again"


def test_the_plist_program_is_the_uv_bin_entry_and_names_no_libexec(tmp_path, uv_bin):
    v = make_venv(tmp_path)
    shim = link_shim(uv_bin, v)
    j = new_plist(v, tmp_path / "root")
    assert j["ProgramArguments"] == [str(shim), "bot", "run", NAME]
    assert "libexec" not in plistlib.dumps(j).decode()
    assert j["EnvironmentVariables"][media.JOB_VAR] == media.JOB_VALUE    # the job's bot run is the job's


# ---- the job's bot run without the media pack: chat-only, as PHONE-145 -----------------


def test_the_jobs_bot_run_without_the_pack_still_execs_the_bot(tmp_path, uv_bin, boot, monkeypatch):
    """Calls on, the media pack gone (a reinstall without [media]): started
    through the plist, `bot run` execs the bot module anyway, and the bot
    comes online for chat and refuses each call itself (bot.py CALLS_MISSING,
    tests/test_bot_media_gone.py). The marker goes no further than bot run."""
    v = make_venv(tmp_path)
    link_shim(uv_bin, v)
    j = new_plist(v, tmp_path / "root")
    assert "DC_CALLS" not in j["EnvironmentVariables"]          # calls on
    monkeypatch.delenv("DC_CALLS", raising=False)
    monkeypatch.setattr(media, "missing", lambda: ["av", "numpy"])
    rc, execd = boot(j, v)
    assert rc == 0, boot.output
    link = v / "libexec" / "session-phone"
    assert execd == (str(link), [str(link), "-m", BOT, NAME])
    assert "media pack" not in boot.output
    assert boot.marker_at_exec is None, "the bot and its children never see the job's marker"


def test_a_plist_from_before_the_marker_refuses_without_the_pack_until_reinstalled(tmp_path, uv_bin, boot,
                                                                                   monkeypatch):
    """A job written by this change's first cut (bin entry, no marker; never
    released) runs its `bot run` as if typed: without the pack it refuses,
    exit 2, and launchd retries every ThrottleInterval, the reason in
    bot.launchd.log. `sessionphone bot install` rewrites it with the marker
    (test_install_rewrites_an_old_plist_in_place)."""
    v = make_venv(tmp_path)
    link_shim(uv_bin, v)
    j = new_plist(v, tmp_path / "root")
    del j["EnvironmentVariables"][media.JOB_VAR]
    monkeypatch.delenv("DC_CALLS", raising=False)
    monkeypatch.setattr(media, "missing", lambda: ["av"])
    rc, execd = boot(j, v)
    assert rc == 2
    assert execd is None
    assert "`bot run` needs the media pack" in boot.output and "(missing: av)." in boot.output


def test_bot_install_still_refuses_a_calls_on_job_without_the_pack(monkeypatch):
    """The marker passes only the job's `bot run`: install, even from a shell
    that carries it, still refuses to write a calls-on job with no pack."""
    monkeypatch.setenv(media.JOB_VAR, media.JOB_VALUE)
    monkeypatch.delenv("DC_CALLS", raising=False)
    monkeypatch.setattr(media, "missing", lambda: ["av"])
    with pytest.raises(media.Missing):
        media.require("bot install")
    media.require("bot run")            # the job's verb passes
    monkeypatch.delenv(media.JOB_VAR)
    with pytest.raises(media.Missing):
        media.require("bot run")        # typed in a shell: refused


def test_an_intact_link_is_exec_d_as_it_is(tmp_path, uv_bin, boot):
    """No rebuild: the link the old install made is the one exec'd, unchanged."""
    v = make_venv(tmp_path)
    link_shim(uv_bin, v)
    link = v / "libexec" / "session-phone"
    ino = link.stat().st_ino
    rc, execd = boot(new_plist(v, tmp_path / "root"), v)
    assert rc == 0
    assert execd == (str(link), [str(link), "-m", BOT, NAME])
    assert link.stat().st_ino == ino


def test_a_link_that_cannot_be_made_execs_the_plain_interpreter(tmp_path, uv_bin, boot, monkeypatch):
    """named_python's own fallback (the interpreter on another filesystem, a
    read-only venv): the bot starts on bin/python, unnamed, and never fails."""
    v = make_venv(tmp_path)
    link_shim(uv_bin, v)
    rebuild(v, "libexec-dir")

    def no_link(*a, **k):
        raise OSError(18, "Cross-device link")
    monkeypatch.setattr(procname.os, "link", no_link)
    rc, execd = boot(new_plist(v, tmp_path / "root"), v)
    assert rc == 0
    py = str(v / "bin" / "python")
    assert execd == (py, [py, "-m", BOT, NAME])


def test_a_framework_cpython_gets_its_link_and_runs_but_the_name_is_lost(tmp_path, uv_bin, boot):
    """Homebrew's CPython is a framework build: bin/python3.x there is a stub
    that re-execs Python.framework/.../Python.app, and macOS names the process
    after THAT file, so ps shows Python, not session-phone (PHONE-323). The
    link is still made and the bot still runs; the name is what is lost.
    Asserted here, not hidden: the exec'd link IS the framework stub."""
    stub = tmp_path / "Cellar" / "python@3.12" / "Frameworks" / "Python.framework" / "Versions" / "3.12" / "bin"
    v = make_venv(tmp_path, real=stub / "python3.12")
    link_shim(uv_bin, v)
    rebuild(v, "link")
    rc, execd = boot(new_plist(v, tmp_path / "root"), v)
    assert rc == 0, "the bot runs"
    link = v / "libexec" / "session-phone"
    assert execd == (str(link), [str(link), "-m", BOT, NAME]), "the link is made and exec'd"
    real = pathlib.Path(os.path.realpath(v / "bin" / "python"))
    assert os.path.samefile(link, real)
    assert "Python.framework" in real.parts, "a framework stub: it re-execs Python.app, the name is lost"


# ---- bot_entry: which file the plist names --------------------------------------------


def test_bot_entry_is_uvs_bin_entry_as_uv_linked_it(tmp_path, uv_bin):
    v = make_venv(tmp_path)
    shim = link_shim(uv_bin, v)
    assert service.bot_entry(prefix=str(v)) == str(shim)      # the link uv wrote, not resolved


def test_bot_entry_skips_a_uv_entry_of_another_install(tmp_path, uv_bin):
    """A plugin venv, a dev checkout: uv's bin entry belongs to some other
    sessionphone, so the job runs this venv's own bin/sessionphone, which a
    rebuild of this venv writes again."""
    v = make_venv(tmp_path)
    _exe(uv_bin / service.ENTRY, "#!/elsewhere/bin/python\n")
    assert service.bot_entry(prefix=str(v)) == str(v / "bin" / service.ENTRY)


def test_bot_entry_with_no_uv_entry_is_the_venvs_own(tmp_path, uv_bin):
    v = make_venv(tmp_path)
    assert service.bot_entry(prefix=str(v)) == str(v / "bin" / service.ENTRY)


def test_bot_entry_outside_the_venv_is_the_one_this_cli_ran_as(tmp_path, uv_bin):
    """A pip --user install puts the entry outside the interpreter's prefix:
    the one this CLI was started as (sys.argv[0])."""
    prefix = tmp_path / "prefix"
    (prefix / "bin").mkdir(parents=True)
    ran_as = _exe(tmp_path / "user-bin" / service.ENTRY, "#!/usr/bin/python3\n")
    assert service.bot_entry(prefix=str(prefix), argv0=str(ran_as)) == str(ran_as)


def test_bot_entry_with_none_refuses_and_never_names_libexec(tmp_path, uv_bin):
    v = make_venv(tmp_path)
    (v / "bin" / service.ENTRY).unlink()
    with pytest.raises(service.NoEntry) as e:
        service.bot_entry(prefix=str(v), argv0=str(tmp_path / "pytest"))
    assert str(uv_bin / service.ENTRY) in str(e.value) and str(v / "bin" / service.ENTRY) in str(e.value)


# ---- bot install rewrites the old plist in place ---------------------------------------


def fix_001_plist(v: pathlib.Path, root: pathlib.Path) -> dict:
    """The job as this change's first cut wrote it: the bin entry, no marker."""
    j = service.job(NAME, entry="/uv/bin/sessionphone", given={"SESSIONPHONE_ROOT": str(root)})
    del j["EnvironmentVariables"][media.JOB_VAR]
    return j


@pytest.mark.parametrize("old", [old_plist, fix_001_plist], ids=["libexec", "no-marker"])
def test_install_rewrites_an_old_plist_in_place(monkeypatch, tmp_path, launchd, given_seat, old):
    """`sessionphone bot install`, run once, turns an old job into the new
    one: the same plist path and label, the new program, the job's marker."""
    root = tmp_path / "root"
    monkeypatch.setenv("SESSIONPHONE_ROOT", str(root))
    monkeypatch.setattr(service.paths, "ensure_private", lambda *a, **k: None)
    p = tmp_path / "LaunchAgents" / f"{service.label(NAME)}.plist"
    monkeypatch.setattr(service, "plist_path", lambda name=None: p)
    monkeypatch.setattr(service.dc_env.socket, "getfqdn", lambda: "mac.example.net")
    callers = tmp_path / "callers.txt"
    callers.write_text("owner@phone.example.org\n")
    monkeypatch.setenv("DC_CALLERS_FILE", str(callers))
    chans = tmp_path / "channels.txt"
    chans.write_text("owner  owner@phone.example.org\n")
    chans.chmod(0o600)
    monkeypatch.setenv("DC_CHANNELS_FILE", str(chans))
    v = tmp_path / "venv"
    p.parent.mkdir(parents=True)
    p.write_bytes(plistlib.dumps(old(v, root)))
    monkeypatch.setattr(service, "bot_entry", lambda: "/uv/bin/sessionphone")
    given_seat(f"{NAME}-chat")
    assert service.install(NAME) == p
    j = plistlib.loads(p.read_bytes())
    assert j["Label"] == service.label(NAME)
    assert j["ProgramArguments"] == ["/uv/bin/sessionphone", "bot", "run", NAME]
    assert "libexec" not in p.read_text()
    assert j["EnvironmentVariables"][media.JOB_VAR] == media.JOB_VALUE
    assert sorted(x.name for x in p.parent.iterdir()) == [p.name], "rewritten, not written beside it"


# ---- bot run NAME -----------------------------------------------------------------------


@pytest.fixture
def run(monkeypatch):
    """`sessionphone bot run [NAME]` with the exec recorded: -> (result, execs)."""
    monkeypatch.setattr(media, "missing", list)
    execd = []
    monkeypatch.setattr(service, "exec_bot", lambda name: execd.append((name, os.environ.get("DC_AGENT"))))
    monkeypatch.delenv("DC_AGENT", raising=False)
    monkeypatch.delenv(media.JOB_VAR, raising=False)        # typed in a shell

    def go(*args, **env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return CliRunner().invoke(cli, ["bot", "run", *args]), execd
    return go


def test_bot_run_name_is_that_bot_and_says_nothing_of_which(run):
    r, execd = run("Ada")
    assert r.exit_code == 0, r.output
    assert execd == [("ada", "ada")]
    assert "bot:" not in r.output


def test_bot_run_name_with_the_same_dc_agent_runs(run):
    r, execd = run(NAME, DC_AGENT="ADA")
    assert r.exit_code == 0, r.output
    assert execd == [(NAME, NAME)]


def test_bot_run_name_against_another_dc_agent_refuses(run):
    r, execd = run(NAME, DC_AGENT="bo")
    assert r.exit_code == 2
    assert "DC_AGENT in this shell names bo" in r.output
    assert execd == []


def test_bot_run_without_the_media_pack_refuses_before_any_exec(run, monkeypatch):
    """Typed in a shell (no job marker), calls on: media's plain refusal, exit 2."""
    monkeypatch.delenv("DC_CALLS", raising=False)
    monkeypatch.setattr(media, "missing", lambda: ["av"])
    r, execd = run(NAME)
    assert r.exit_code == 2
    assert "(missing: av)." in r.output
    assert execd == []
