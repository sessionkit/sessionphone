"""bin/dc-xdc-find: the msg id of a saved webxdc by its sha256.

The real tool as a subprocess, against a scratch DC_ROOT and HOME. Fakes only.
"""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parent.parent / "bin"
SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))

BODY = b"the guide app"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def run(tmp_path, *args):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("DC_", "PIP_CHAT_", "SESSIONPHONE_"))}
    e.update(HOME=str(tmp_path / "home"), TMPDIR=str(tmp_path / "tmp"), DC_ROOT=str(tmp_path / "root"))
    return subprocess.run([str(BIN / "dc-xdc-find"), *args], env=e, capture_output=True,
                          text=True, timeout=60, check=False)


@pytest.fixture
def saved(tmp_path):
    """The save_dir the tool reports, found by a probe run of the same lookup."""
    (tmp_path / "home").mkdir()
    (tmp_path / "tmp").mkdir()
    code = ("import sys; sys.path.insert(0, sys.argv[1]);"
            "from sessionphone import settings; from sessionphone.bridge import dc_env;"
            "print(settings.policy(dc_env.AGENT, dc_env.home_dir()).save_dir)")
    e = {k: v for k, v in os.environ.items() if not k.startswith(("DC_", "PIP_CHAT_", "SESSIONPHONE_"))}
    e.update(HOME=str(tmp_path / "home"), DC_ROOT=str(tmp_path / "root"))
    r = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], env=e, capture_output=True,
                       text=True, check=True)
    return Path(r.stdout.strip())


def put(d, name, body):
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(body)


def test_two_matches_pick_the_higher_id(tmp_path, saved):
    c = saved / "chat-12"
    put(c, "7-app.xdc", BODY)
    put(c, "9-app.xdc", BODY)
    put(c, "8-app.xdc", BODY)
    r = run(tmp_path, "12", sha(BODY))
    assert (r.returncode, r.stdout) == (0, "9\n"), r.stderr


def test_ids_compare_as_numbers_not_text(tmp_path, saved):
    c = saved / "chat-12"
    put(c, "99-a.xdc", BODY)
    put(c, "100-a.xdc", BODY)
    assert run(tmp_path, "12", sha(BODY)).stdout == "100\n"


def test_a_higher_id_that_does_not_match_is_skipped(tmp_path, saved):
    c = saved / "chat-12"
    put(c, "7-app.xdc", BODY)
    put(c, "20-other.xdc", b"something else")
    assert run(tmp_path, "12", sha(BODY)).stdout == "7\n"


def test_untrusted_and_other_chats_are_ignored(tmp_path, saved):
    put(saved / "chat-12", "3-app.xdc", BODY)
    put(saved / "untrusted" / "chat-12", "50-app.xdc", BODY)
    put(saved / "chat-13", "60-app.xdc", BODY)
    r = run(tmp_path, "12", sha(BODY))
    assert r.stdout == "3\n", r.stderr
    put(saved / "chat-14", "1-x.xdc", b"x")
    r = run(tmp_path, "14", sha(BODY))
    assert (r.returncode, r.stdout) == (3, "")


def test_ref_as_a_file_and_as_upper_case_hex(tmp_path, saved):
    put(saved / "chat-5", "11-app.xdc", BODY)
    f = tmp_path / "guide.bin"
    f.write_bytes(BODY)
    assert run(tmp_path, "5", str(f)).stdout == "11\n"
    r = run(tmp_path, "5", sha(BODY).upper())
    assert (r.returncode, r.stdout) == (0, "11\n")


def test_a_name_not_ending_xdc_is_ignored(tmp_path, saved):
    c = saved / "chat-5"
    put(c, "30-app.xdc.txt", BODY)
    put(c, "31-app.zip", BODY)
    put(c, "app.xdc", BODY)
    put(c, "4-app.xdc", BODY)
    assert run(tmp_path, "5", sha(BODY)).stdout == "4\n"


def test_no_match_exits_3_naming_folder_and_count(tmp_path, saved):
    put(saved / "chat-5", "4-a.xdc", b"a")
    put(saved / "chat-5", "5-b.xdc", b"b")
    r = run(tmp_path, "5", sha(BODY))
    assert r.returncode == 3 and r.stdout == ""
    assert str(saved / "chat-5") in r.stderr and "2" in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_missing_folder_exits_3(tmp_path, saved):
    r = run(tmp_path, "5", sha(BODY))
    assert r.returncode == 3 and r.stdout == "" and "chat-5" in r.stderr


@pytest.mark.parametrize("chat", ["0", "-1", "abc", "1.5", ""])
def test_a_bad_chat_id_exits_1(tmp_path, saved, chat):
    r = run(tmp_path, chat, sha(BODY))
    assert r.returncode == 1 and r.stdout == "" and "usage" in r.stderr


@pytest.mark.parametrize("ref", ["nothex", "ab" * 31, "ab" * 33, "g" * 64])
def test_a_bad_ref_exits_1(tmp_path, saved, ref):
    r = run(tmp_path, "5", ref)
    assert r.returncode == 1 and r.stdout == "" and "usage" in r.stderr


def test_wrong_arg_count_exits_1(tmp_path, saved):
    assert run(tmp_path, "5").returncode == 1


def test_help_prints_the_docstring(tmp_path, saved):
    r = run(tmp_path, "--help")
    assert r.returncode == 0 and r.stdout.startswith("dc-xdc-find CHAT_ID REF")
