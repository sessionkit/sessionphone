"""With no DC_TTS_MODEL the bridge speaks a clone voice with VoiceMode's model.

Every environ and env file here is made by the test and passed in; HOME and
TMPDIR are scratch, so no real VoiceMode setting is ever read.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
KEY = "VOICEMODE_IMPRESSIONS_MODEL"


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    for var, name in (("HOME", "home"), ("TMPDIR", "tmp")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(var, str(tmp_path / name))


@pytest.fixture
def dc_env():
    from sessionphone.bridge import dc_env
    return dc_env


def _file(tmp_path, text):
    p = tmp_path / "voicemode.env"
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize("name", ["DC_TTS_MODEL", "PIP_CHAT_TTS_MODEL"])
def test_the_bridges_own_setting_wins(dc_env, tmp_path, name):
    f = _file(tmp_path, f"{KEY}=from-file\n")
    assert dc_env.clone_model({name: "own", KEY: "from-environ"}, f) == "own"


def test_the_environments_voicemode_model_wins_over_the_file(dc_env, tmp_path):
    f = _file(tmp_path, f"{KEY}=from-file\n")
    assert dc_env.clone_model({KEY: "from-environ"}, f) == "from-environ"


def test_the_files_voicemode_model_is_used(dc_env, tmp_path):
    f = _file(tmp_path, f"{KEY}=from-file\n")
    assert dc_env.clone_model({}, f) == "from-file"


def test_with_nothing_set_it_is_voicemodes_default(dc_env, tmp_path):
    assert dc_env.VOICEMODE_CLONE_MODEL == "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-4bit"
    assert dc_env.clone_model({}, tmp_path / "absent") == dc_env.VOICEMODE_CLONE_MODEL


def test_an_empty_setting_counts_as_not_set(dc_env, tmp_path):
    f = _file(tmp_path, f"{KEY}=from-file\n")
    assert dc_env.clone_model({"DC_TTS_MODEL": "", KEY: "from-environ"}, f) == "from-environ"
    assert dc_env.clone_model({"DC_TTS_MODEL": "", KEY: ""}, f) == "from-file"


@pytest.mark.parametrize("text, value", [
    (f"{KEY}=plain\n", "plain"),
    (f"   {KEY}=indented\n", "indented"),
    (f"export {KEY}=exported\n", "exported"),
    (f'{KEY}="double"\n', "double"),
    (f"{KEY}='single'\n", "single"),
    (f'{KEY}="a # b"\n', "a # b"),
    (f'{KEY}="quoted"  # note\n', "quoted"),
    (f"{KEY}=\"unmatched'\n", "\"unmatched'"),
    (f"{KEY}=\"\"twice\"\"\n", '"twice"'),
    (f"{KEY}=bare  # full quality\n", "bare"),
    (f"{KEY}=a#b\n", "a#b"),
    (f"{KEY}=spaced   \n", "spaced"),
    (f"{KEY}=first\n{KEY}=last\n", "last"),
    (f"{KEY}=kept\n# {KEY}=commented  # full quality\n", "kept"),
    (f"# {KEY}=commented\n", None),
    (f"   #{KEY}=commented\n", None),
    (f"{KEY}=\n", None),
    (f'{KEY}=""\n', None),
    (f"{KEY}= # only a comment\n", None),
    (f"{KEY}=first\n{KEY}=\n", None),
    (f"OTHER_{KEY}=other\n{KEY}_2=other\n", None),
])
def test_env_file_value(dc_env, tmp_path, text, value):
    assert dc_env.env_file_value(_file(tmp_path, text), KEY) == value


def test_a_file_that_cannot_be_read_gives_none(dc_env, tmp_path):
    assert dc_env.env_file_value(tmp_path / "absent", KEY) is None
    (tmp_path / "folder").mkdir()
    assert dc_env.env_file_value(tmp_path / "folder", KEY) is None
    bad = tmp_path / "binary"
    bad.write_bytes(b"\xff\xfe\x00")
    assert dc_env.env_file_value(bad, KEY) is None


def test_calls_takes_its_model_from_clone_model():
    # read as text: importing calls pulls the media pack
    lines = (ROOT / "src/sessionphone/bridge/calls.py").read_text(encoding="utf-8").splitlines()
    assert "TTS_MODEL = dc_env.clone_model()" in lines
    assert not [ln for ln in lines if "TTS_MODEL" in ln and 'Base-bf16")' in ln]
