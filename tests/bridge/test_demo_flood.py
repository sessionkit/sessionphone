"""What a stranger can fill (bridge/demo.py): their files are emptied, their
messages are gone in minutes, and the demo ends itself before its volume is
so full that core has no room to clear it.
"""
import os
import sys
import types

import pytest
from test_demo_profile import ADDRESS, FakeAccount, files, logged, started  # noqa: F401 - pytest puts this folder on the path

from sessionphone.bridge import bot, calls, demo, democall

NOW = 1_800_000_000.0


def put(folder, name, age=0.0, data=b"a stranger's"):
    path = folder / name
    path.write_bytes(data)
    os.utime(path, (NOW - age, NOW - age))
    return path


# ---- the messages

def test_a_message_outlives_the_longest_call():
    """A call's ring is a message: core deletes it with the rest, and then the call cannot be ended."""
    assert demo.RETENTION_S > democall.HARD_MAX_S


# ---- the files

def test_every_file_is_emptied_and_none_is_removed(files, logged):  # noqa: F811
    old, new, later = put(files, "a.jpg", 999), put(files, "b"), put(files, "c", -50)
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 3
    assert [p.stat().st_size for p in (old, new, later)] == [0, 0, 0]
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 0, "an empty file is not counted again"
    assert logged == []


def test_a_sweeps_age_spares_what_core_has_just_written(files, logged):  # noqa: F811
    old, new = put(files, "old", 60), put(files, "new", 59)
    assert demo.empty_blobs(FakeAccount(), logged.append, 60.0, NOW) == 1
    assert (old.stat().st_size, new.stat().st_size) == (0, 12)


@pytest.mark.parametrize("where", ["$BLOBDIR/me.png", "/somewhere/else/me.png", "me.png"])
def test_the_accounts_own_picture_is_kept(where, files, logged):  # noqa: F811
    mine, theirs = put(files, "me.png"), put(files, "me.png.jpg")
    assert demo.empty_blobs(FakeAccount({"selfavatar": where}), logged.append, now=NOW) == 1
    assert mine.stat().st_size == 12 and theirs.stat().st_size == 0


def test_a_link_and_a_folder_are_left_as_they_are(files, tmp_path, logged):  # noqa: F811
    outside = put(tmp_path, "outside")
    (files / "link").symlink_to(outside)
    (files / "folder").mkdir()
    inside = put(files / "folder", "inside")
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 0
    assert outside.stat().st_size == inside.stat().st_size == 12 and logged == []


def test_a_file_that_turns_into_a_link_is_not_followed(files, tmp_path, logged, monkeypatch):  # noqa: F811
    """Between the look and the opening: the open itself refuses a link."""
    outside, path = put(tmp_path, "outside"), put(files, "x")
    real = os.open

    def swapped(name, flags, *a, **kw):
        path.unlink()
        path.symlink_to(outside)
        return real(name, flags, *a, **kw)
    monkeypatch.setattr(demo.os, "open", swapped)
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 0
    assert outside.stat().st_size == 12 and "1 file(s)" in logged[0]


def test_files_that_cannot_be_emptied_are_counted_and_not_named(files, logged):  # noqa: F811
    for name in (ADDRESS, ADDRESS + ".2"):
        put(files, name).chmod(0o400)
    fine = put(files, "fine")
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 1 and fine.stat().st_size == 0
    assert len(logged) == 1 and "2 file(s)" in logged[0] and ADDRESS not in logged[0]


def test_a_file_core_took_away_first_is_no_failure(files, logged, monkeypatch):  # noqa: F811
    path, real = put(files, "x"), os.open

    def gone(name, *a, **kw):
        path.unlink()
        return real(name, *a, **kw)
    monkeypatch.setattr(demo.os, "open", gone)
    assert demo.empty_blobs(FakeAccount(), logged.append, now=NOW) == 0 and logged == []


def test_a_starts_wipe_empties_every_file_and_says_how_many(files, logged):  # noqa: F811
    path = put(files, "x", -5)
    assert demo.wipe(FakeAccount(), logged.append) is None
    assert path.stat().st_size == 0 and "emptied 1 file(s)" in logged[-1]


def test_a_wipe_that_cannot_list_the_files_refuses_with_the_bot_flag_off(tmp_path, logged):  # noqa: F811
    a = FakeAccount()
    a.blobs = tmp_path / ADDRESS
    why = demo.wipe(a, logged.append)
    assert "could not list the files" in why and ADDRESS not in why and a.config["bot"] == "0"


def test_a_sweep_empties_the_old_files_alone(files, logged, monkeypatch):  # noqa: F811
    monkeypatch.setattr(demo.time, "time", lambda: NOW)
    old, new = put(files, "old", demo.BLOB_KEEP_S), put(files, "new", demo.BLOB_KEEP_S - 1)
    assert demo.sweep(FakeAccount(), demo.Known(), set, logged.append) == 0
    assert (old.stat().st_size, new.stat().st_size) == (0, 12) and "emptied 1 file(s)" in logged[-1]


def test_a_sweep_that_cannot_list_the_files_says_so_and_runs_on(tmp_path, logged):  # noqa: F811
    a = FakeAccount()
    a.blobs = tmp_path / ADDRESS
    assert demo.sweep(a, demo.Known(), set, logged.append) == 0
    assert "could not be listed (FileNotFoundError)" in logged[-1] and ADDRESS not in logged[-1]


# ---- the log

@pytest.mark.parametrize("lines,want", [(b"", b""), (b"one\ntwo\n", b"one\ntwo\n"), (b"0123\n5678\n", b"0123\n5678\n"),
                                        (b"x\n0123\n5678\n", b"0123\n5678\n"), (b"xxx0123\n5678\n", b"5678\n"),
                                        (b"0123456789abcdef", b"")])
def test_a_start_keeps_the_logs_last_bytes_from_a_whole_line_on(lines, want, tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "LOG_KEEP", 10)
    path = tmp_path / "bot.log"
    path.write_bytes(lines)
    demo.cut_log(path)
    assert path.read_bytes() == want
    demo.cut_log(tmp_path / "none")
    assert not (tmp_path / "none").exists()


def test_main_cuts_the_log_before_it_writes_to_it(tmp_path, monkeypatch, logged):  # noqa: F811
    a, cut = FakeAccount(), []
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    monkeypatch.setattr(demo, "cut_log", lambda path: cut.append((path, len(logged))))
    monkeypatch.setattr(bot, "alive_or_exit", lambda thread, dog: sys.exit(0))
    with pytest.raises(SystemExit):
        demo.main(bot)
    assert cut == [(bot.LOG, 0)]


def test_a_log_that_cannot_be_cut_stops_no_start(tmp_path, monkeypatch, logged):  # noqa: F811
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[])

    def fail(path):
        raise PermissionError(ADDRESS)
    monkeypatch.setattr(demo, "cut_log", fail)
    monkeypatch.setattr(bot, "alive_or_exit", lambda thread, dog: sys.exit(0))
    with pytest.raises(SystemExit):
        demo.main(bot)
    assert a.online and "could not be cut (PermissionError)" in logged[0]


# ---- the volume

def statvfs(monkeypatch, size, free, spare=0):
    """A volume of SIZE bytes, FREE of them for us and SPARE more for root alone."""
    monkeypatch.setattr(demo.os, "statvfs", lambda root: types.SimpleNamespace(
        f_frsize=4096, f_bsize=1 << 20, f_blocks=size // 4096, f_bavail=free // 4096, f_bfree=(free + spare) // 4096))


def test_room_is_what_we_may_use_and_the_size_in_bytes(monkeypatch):
    statvfs(monkeypatch, 1 << 30, 1 << 28, spare=1 << 28)
    assert demo.room("/x") == (0.75, 1 << 30)


def test_the_demo_starts_on_a_small_volume_alone_however_full_it_is(monkeypatch):
    statvfs(monkeypatch, demo.VOLUME_MAX, 0)
    assert demo.volume_problem("/x") is None, "a full one starts: only going online frees it"
    statvfs(monkeypatch, demo.VOLUME_MAX + 4096, demo.VOLUME_MAX)
    assert "volume of 2 GB" in demo.volume_problem("/x")


def test_a_volume_that_cannot_be_read_refuses(tmp_path):
    assert "FileNotFoundError" in demo.volume_problem(tmp_path / "none")


def test_main_refuses_the_machines_own_disk(tmp_path, monkeypatch, logged, capsys):  # noqa: F811
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    monkeypatch.setattr(demo, "room", lambda root: (0.1, 500 << 30))
    with pytest.raises(SystemExit) as got:
        demo.main(bot)
    assert got.value.code == 2 and a.online == [] and "volume of 500 GB" in capsys.readouterr().err


def looks(tmp_path, monkeypatch, logged, shares, call=False):  # noqa: F811
    """Run demo.main() a second a turn, its volume SHARES full at each look
    in turn. -> (the exit code, the seconds up at each look)."""
    a, clock, at, shares = FakeAccount(), types.SimpleNamespace(t=1000.0), [], list(shares)
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    monkeypatch.setattr(bot, "CALLS_MISSING", [])
    monkeypatch.setattr(bot, "calls", calls)
    sessions = {50: types.SimpleNamespace(chat_id=17)} if call else {}
    monkeypatch.setattr(democall, "arm", lambda *args: types.SimpleNamespace(sessions=sessions, stop_s=0.0))
    monkeypatch.setattr(bot, "alive_or_exit", lambda thread, dog: None)
    monkeypatch.setattr(demo.time, "monotonic", lambda: clock.t)

    def second(secs):
        clock.t += 1
        assert clock.t < 1200, "it ran on"

    def room(root):
        assert root == bot.dc_env.ROOT
        if clock.t == 1000:                 # the start's own question: how large is it?
            return 0.99, 1 << 30
        at.append(clock.t - 1000)
        return shares.pop(0), 1 << 30
    monkeypatch.setattr(demo.time, "sleep", second)
    monkeypatch.setattr(demo, "room", room)
    try:
        demo.main(bot)
    except (SystemExit, IndexError) as e:
        return getattr(e, "code", None), at
    raise AssertionError("main returned")


@pytest.mark.parametrize("call", [False, True])
def test_main_ends_itself_on_two_full_looks_in_a_row_a_call_up_or_not(call, tmp_path, monkeypatch, logged):  # noqa: F811
    code, at = looks(tmp_path, monkeypatch, logged, [0.1, 0.4, 0.4], call)
    assert (code, at) == (demo.FULL_EXIT, [20, 25, 30])
    assert "40 percent full" in logged[-1] and f"exiting {demo.FULL_EXIT}" in logged[-1]


def test_one_full_look_alone_ends_nothing(tmp_path, monkeypatch, logged):  # noqa: F811
    code, at = looks(tmp_path, monkeypatch, logged, [0.9, 0.39, 0.9, 0.1])
    assert code is None and len(at) == 5, "it looked on until this test had no more to say"


def test_the_full_exit_is_no_other_exits_number():
    assert demo.FULL_EXIT not in (0, 1, 2, demo.RESTART_EXIT, bot.OFFLINE_EXIT)
    assert demo.FULL < 0.5, "clearing needs as much room again"


# ---- core's own end

@pytest.mark.parametrize("code, how", [(None, None), (-11, "by signal 11"), (-9, "by signal 9"), (1, "with exit 1"),
                                       (0, "with exit 0")])
def test_how_core_ended(code, how):
    assert demo.core_ended(types.SimpleNamespace(process=types.SimpleNamespace(poll=lambda: code))) == how


@pytest.mark.parametrize("call", [False, True])
def test_main_ends_with_a_crashs_code_as_soon_as_core_is_gone(call, tmp_path, monkeypatch, logged):  # noqa: F811
    """Not after the watchdog's five minutes with its 3: the runner tells of a crash, and a dead core is one."""
    ends = [None] * 7 + ["by signal 11"]
    monkeypatch.setattr(demo, "core_ended", lambda rpc: ends.pop(0))
    code, at = looks(tmp_path, monkeypatch, logged, [], call)
    assert (code, at, ends) == (1, [], [])
    assert "core's process ended by signal 11" in logged[-1] and "FATAL" in logged[-1]
