"""The bot as a systemd unit: `bot install`, `status` and `uninstall` on Linux.

Two halves. The unit's text: what service.job() says must arrive in the bot
byte for byte, though systemd reads each key by its own rules (tried on systemd
255 with the values below; these tests hold what was found there). And the
verbs, against a fake systemd that, as the real one, knows a unit's file only
from its last daemon-reload. No test here runs the real systemctl.
"""
import pathlib
import plistlib
import stat
import subprocess
import sys

import pytest
from click.testing import CliRunner

from sessionphone import hearing, service, settings, systemd
from sessionphone.bridge import dc_env
from sessionphone.cli import main as cli

DEFAULT_FILE = settings.FILE            # read at import, before conftest moves it
OWNER = "owner@phone.example.org"
ODD = ["one two", "50% $HOME ${HOME} $$ %%", 'q"q b\\b', "it's", "x;y #z", ";", "\\n not a line", "a\nb\tc", "\x1b[0m",
       "ünï", "", "%h", "-x", " lead", "trail ", "a=b=c"]


def _a_job(**over) -> dict:
    return {"Label": "dev.sessionkit.phone.bot.ada", "ProgramArguments": ["/home/ada/bin/sessionphone", "bot", "run", "ada"],
            "EnvironmentVariables": {"DC_AGENT": "ada"}, "WorkingDirectory": "/home/ada/root",
            "StandardOutPath": "/home/ada/log/bot.log", "StandardErrorPath": "/home/ada/log/bot.log", **over}


# ---- the text ------------------------------------------------------------------

def test_the_unit_whole():
    assert systemd.unit_text(_a_job()) == """\
[Unit]
Description=dev.sessionkit.phone.bot.ada
StartLimitIntervalSec=0

[Service]
Type=exec
ExecStart="/home/ada/bin/sessionphone" "bot" "run" "ada"
WorkingDirectory=/home/ada/root
Environment="DC_AGENT=ada"
Restart=always
RestartSec=5
KillMode=mixed
TimeoutStopSec=20
StandardOutput=append:/home/ada/log/bot.log
StandardError=append:/home/ada/log/bot.log

[Install]
WantedBy=default.target
"""


def test_a_dollar_is_doubled_in_an_argument_and_nowhere_else():
    """systemd expands $ in ExecStart's arguments, not in the program, and not
    in the environment: `$$` there would stay two."""
    text = systemd.unit_text(_a_job(ProgramArguments=["/a$b/bot", "c$d"], EnvironmentVariables={"K": "e$f"},
                                    WorkingDirectory="/g$h"))
    assert 'ExecStart="/a$b/bot" "c$$d"\n' in text
    assert 'Environment="K=e$f"\n' in text and "WorkingDirectory=/g$h\n" in text


def test_a_folder_with_a_space_is_not_quoted_where_a_quote_is_part_of_the_path():
    text = systemd.unit_text(_a_job(WorkingDirectory="/a b%c", StandardOutPath="/a b/50%.log"))
    assert "WorkingDirectory=/a b%%c\n" in text and "StandardOutput=append:/a b/50%%.log\n" in text


def test_every_value_comes_back_as_it_was():
    job = _a_job(ProgramArguments=["/a b%c$d/bot", *ODD], WorkingDirectory="/a b%c$d",
                 EnvironmentVariables={f"V{i}": v for i, v in enumerate(ODD)}, StandardOutPath="/a b/50% $x.log")
    back = systemd.read_unit(systemd.unit_text(job))
    assert back == {k: v for k, v in job.items() if k != "Label"}


@pytest.mark.parametrize("value", ODD, ids=repr)
def test_no_value_starts_a_line_of_its_own(value):
    lines = systemd.unit_text(_a_job(EnvironmentVariables={"K": value})).splitlines()
    assert len([ln for ln in lines if ln.startswith("Environment=")]) == 1
    assert len(lines) == len(systemd.unit_text(_a_job()).splitlines())


@pytest.mark.parametrize("key", ["ProgramArguments", "WorkingDirectory", "StandardOutPath", "StandardErrorPath"])
@pytest.mark.parametrize("path", ['/a"b', "/a'b", "/a\\b", "/a\nb", "/a "], ids=repr)
def test_a_path_no_unit_can_carry_is_refused(key, path):
    with pytest.raises(systemd.BadPath, match="bot run"):
        systemd.unit_text(_a_job(**{key: [path] if key == "ProgramArguments" else path}))


def test_a_line_written_by_hand_is_read_too():
    got = systemd.read_unit("# mine\n[Service]\nEnvironment=A=1 \"B=two words\"\nEnvironment=C=3\nNonsense\n")
    assert got == {"EnvironmentVariables": {"A": "1", "B": "two words", "C": "3"}}


def test_the_units_folder_follows_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert systemd.unit_path("x") == tmp_path / ".config/systemd/user/x.service"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    assert systemd.unit_path("x") == tmp_path / "c/systemd/user/x.service"
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")       # the XDG rule: not absolute, not used
    assert systemd.unit_path("x") == tmp_path / ".config/systemd/user/x.service"


# ---- the verbs -----------------------------------------------------------------

class Systemd:
    """`systemctl --user`, with one state a unit. READ holds the files as the
    last daemon-reload found them. BAD answers a verb with a failure."""

    def __init__(self):
        self.read: dict[str, str] = {}
        self.up: dict[str, str] = {}            # name -> ActiveState
        self.enabled: set[str] = set()
        self.pid = "4242"
        self.bad: dict[str, str] = {}
        self.calls: list[tuple] = []

    def __call__(self, *args):
        self.calls.append(args)
        verb, name = args[0], args[1] if len(args) > 1 else ""
        if verb in self.bad:
            return subprocess.CompletedProcess(args, 1, "", self.bad[verb] + "\nSee the journal.\n")
        rc, out = 0, ""
        if verb == "daemon-reload":
            folder = systemd.unit_path("x").parent
            self.read = {p.name: p.read_text() for p in folder.glob("*.service")}
        elif verb == "show":
            state = self.up.get(name, "inactive")
            pid = self.pid if state == "active" else "0"
            out = f"MainPID={pid}\nExecMainStatus={'2' if state == 'activating' else '0'}\nActiveState={state}\n"
        elif verb == "stop":
            self.up.pop(name, None)
        elif verb in ("enable", "disable", "restart"):
            if name not in self.read:
                return subprocess.CompletedProcess(args, 1, "", f"Unit {name} does not exist.\n")
            if verb == "restart":
                self.up[name] = "active"
            else:
                (self.enabled.add if verb == "enable" else self.enabled.discard)(name)
        return subprocess.CompletedProcess(args, rc, out, "")

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls if c[0] not in ("show", "show-environment")]


ADA = "dev.sessionkit.phone.bot.ada.service"


@pytest.fixture
def linux(monkeypatch, tmp_path, clock, given_seat):
    """A Linux host whose user has systemd; a bot, ada, that may be installed."""
    home, tools, root = tmp_path / "home", tmp_path / "tools", tmp_path / "root"
    for d in (home, tools):
        d.mkdir()
    root.mkdir(mode=0o700)
    (tools / "systemctl").write_text("#!/bin/sh\nexit 9\n")
    (tools / "systemctl").chmod(0o755)
    for k in ("XDG_BIN_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "UV_TOOL_BIN_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    monkeypatch.setenv("SESSIONPHONE_ROOT", str(root))
    monkeypatch.setenv("DC_AGENT", "ada")
    monkeypatch.setattr(settings, "FILE", DEFAULT_FILE)      # under the scratch HOME
    monkeypatch.setattr(dc_env.socket, "getfqdn", lambda: "box.example.net")
    monkeypatch.setattr(service, "launchd", lambda: False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(service, "_launchctl", lambda *a: pytest.fail(f"launchctl on Linux: {a}"))
    monkeypatch.setattr(service, "bot_entry", lambda *a, **k: "/opt/bin/sessionphone")
    monkeypatch.setattr(hearing, "RUN", lambda argv, **kw: subprocess.CompletedProcess(argv, 7, "", ""))
    monkeypatch.setattr(hearing, "under_kit", lambda shell: False)
    given_seat("ada-chat")
    fake = Systemd()
    monkeypatch.setattr(systemd, "_systemctl", fake)
    return fake


def _run(*argv):
    return CliRunner().invoke(cli, ["bot", *argv])


def _unit(name=ADA) -> pathlib.Path:
    return systemd.unit_path("x").with_name(name)


def test_install_writes_the_unit_and_starts_it(linux):
    r = _run("install", "--owner", OWNER)
    assert r.exit_code == 0, r.output
    p = _unit()
    assert f"installed: {p}\n" in r.output and "running:   pid 4242\n" in r.output
    assert "launchd" not in r.output and "plist" not in r.output
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and not list(p.parent.glob("*.part"))
    assert linux.read[ADA] == p.read_text(), "started from a unit systemd had not read"
    assert linux.up == {ADA: "active"} and linux.enabled == {ADA}
    job = service.job("ada", entry="/opt/bin/sessionphone")
    back = service.read_job(p)
    assert back["ProgramArguments"] == job["ProgramArguments"] == ["/opt/bin/sessionphone", "bot", "run", "ada"]
    assert back["StandardErrorPath"].endswith("/log/ada/bot.systemd.log")
    assert pathlib.Path(back["StandardErrorPath"]).parent.is_dir(), "systemd makes no folder for a log"
    assert not (pathlib.Path.home() / "Library").exists()


def test_a_second_install_stops_the_old_job_first(linux):
    assert _run("install", "--owner", OWNER).exit_code == 0
    linux.calls.clear()
    assert _run("install").exit_code == 0
    v = linux.verbs()
    assert v.index("stop") < v.index("daemon-reload") < v.index("enable") < v.index("restart")
    assert linux.up == {ADA: "active"}


def test_status_reads_the_unit_back(linux, monkeypatch):
    monkeypatch.setenv("DC_STT_URL", "mlx-audio+http://127.0.0.1:9/of-the-job")
    assert _run("install", "--owner", OWNER).exit_code == 0
    monkeypatch.delenv("DC_STT_URL")
    r = _run("status")
    assert r.exit_code == 0, r.output
    assert "job:     dev.sessionkit.phone.bot.ada (installed)\nrunning: pid 4242\n" in r.output
    assert "/of-the-job" in r.output, "judged on this shell, not on the job"


def test_status_of_a_bot_between_two_starts(linux):
    """A bot that refuses to start is loaded, with no pid: its last exit is said."""
    assert _run("install", "--owner", OWNER).exit_code == 0
    linux.up[ADA] = "activating"
    r = _run("status")
    assert r.exit_code == 1 and "running: no (last exit 2)\n" in r.output


def test_status_with_nothing_installed(linux):
    r = _run("status")
    assert r.exit_code == 1 and "(not installed)" in r.output and "running: no\n" in r.output


def test_uninstall_leaves_no_unit_and_no_process(linux):
    assert _run("install", "--owner", OWNER).exit_code == 0
    r = _run("uninstall")
    assert r.exit_code == 0
    assert r.output == "removed systemd unit dev.sessionkit.phone.bot.ada (stopped, unit removed)\n"
    assert not _unit().exists() and linux.up == {} and linux.enabled == set() and linux.read == {}
    assert _run("uninstall").output == "no systemd unit was installed\n"


def test_uninstall_stops_a_bot_whose_unit_file_is_gone(linux):
    assert _run("install", "--owner", OWNER).exit_code == 0
    _unit().unlink()
    linux("daemon-reload")
    assert _run("uninstall").output == "removed systemd unit dev.sessionkit.phone.bot.ada (stopped)\n"
    assert linux.up == {}


@pytest.mark.parametrize("verb", ["daemon-reload", "enable", "restart"])
def test_a_unit_that_does_not_start_is_not_called_installed(linux, verb):
    linux.bad[verb] = "Job for the unit failed."
    r = _run("install", "--owner", OWNER)
    assert r.exit_code == 1 and "installed:" not in r.output
    assert f"systemctl --user {verb}" in r.output and "Job for the unit failed" in r.output
    assert "See the journal" not in r.output


@pytest.mark.parametrize("verb", ["uninstall", "install"])
def test_a_bot_that_does_not_stop_is_not_called_stopped(linux, verb):
    assert _run("install", "--owner", OWNER).exit_code == 0
    was = _unit().read_text()
    linux.bad["stop"] = "Connection timed out"
    r = _run(verb)
    assert r.exit_code == 1 and f"{ADA} still runs" in r.output and "Connection timed out" in r.output
    assert "stopped" not in r.output and "installed:" not in r.output
    assert _unit().read_text() == was, "a running bot lost its unit"


def test_replace_retires_the_other_bots_unit(linux, monkeypatch, given_seat):
    assert _run("install", "--owner", OWNER).exit_code == 0
    monkeypatch.setenv("DC_AGENT", "bob")
    given_seat("bob-chat")
    r = _run("install", "--replace", "ada")
    assert r.exit_code == 0, r.output
    assert "systemd unit dev.sessionkit.phone.bot.ada stopped, unit removed\n" in r.output
    assert set(linux.up) == {ADA.replace("ada", "bob")} and not _unit().exists()


def test_a_live_call_refuses_as_on_a_mac(linux, monkeypatch):
    """The guard judges the job's own environment, read back from its unit."""
    assert _run("install", "--owner", OWNER).exit_code == 0
    seen = []
    monkeypatch.setattr(service, "live_call", lambda env: seen.append(env["SESSIONPHONE_ROOT"]) or
                        {"path": "/x", "call_id": 1, "chat_id": 2, "since": 0})
    monkeypatch.setenv("SESSIONPHONE_ROOT", "/another/root")
    r = _run("uninstall")
    assert r.exit_code == 2 and service.CALL_LIVE in r.output
    assert seen[0].endswith("/root") and seen[0] != "/another/root" and linux.up == {ADA: "active"}


def test_a_path_no_unit_can_carry_refuses_before_any_write(linux, monkeypatch, tmp_path):
    odd = tmp_path / "it's"
    odd.mkdir(mode=0o700)
    monkeypatch.setenv("SESSIONPHONE_ROOT", str(odd))
    r = _run("install", "--owner", OWNER)
    assert r.exit_code == 2 and "systemd cannot use the path" in r.output
    assert linux.verbs() == [] and not _unit().parent.exists() and not list(odd.iterdir())


@pytest.mark.parametrize("verb", ["install", "status", "uninstall"])
def test_a_user_systemd_does_not_answer_is_one_plain_line(linux, verb):
    """`su - ada`, or a container: systemctl is there, and no user manager is."""
    linux.bad["show-environment"] = "Failed to connect to bus: No medium found"
    r = _run(verb)
    assert r.exit_code == 2 and r.stdout == ""
    assert r.stderr == (f"sessionphone bot {verb}: systemd does not answer for this user (Failed to connect to "
                        "bus: No medium found). Run the bot with `sessionphone bot run`.\n")


def test_a_mac_never_asks_systemd(monkeypatch, tmp_path):
    """conftest's world: launchd is there. The plist is what plistlib writes."""
    assert not service.systemd_host()
    assert service.job_path("ada") == service.plist_path("ada")
    p = tmp_path / "job.plist"
    service._write_job(p, _a_job())
    assert p.read_bytes() == plistlib.dumps(_a_job()) and stat.S_IMODE(p.stat().st_mode) == 0o600
    assert service.read_job(p) == _a_job()
    assert service.job_words() == ("launchd job", "booted out", "plist removed")
