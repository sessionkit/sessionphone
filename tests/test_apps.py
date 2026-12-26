"""The webxdc apps sessionphone ships, and `sessionphone app` (PHONE-165 part 4).

The Guide Trail is package data under src/sessionphone/apps/guide-trail/,
built into a .xdc by `sessionphone app build`: a zip with index.html at its
root, no webxdc.js (the messenger provides it), the same bytes from the same
tree. These tests pin the build, the app's one rendering rule (C3: payload
strings reach the page through textContent only) and that nothing private or
dead (C4: the spike's trail.py readers) ships with it.

Fakes only: scratch roots and scratch app trees, no Delta Chat.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import stat
import struct
import subprocess
import tomllib
import zipfile
from pathlib import Path

import pytest
from click.testing import CliRunner

from sessionphone import apps
from sessionphone.cli import main

ROOT = Path(__file__).resolve().parent.parent
TRAIL = ROOT / "src" / "sessionphone" / "apps" / "guide-trail"
INDEX = TRAIL / "index.html"
# The Guide Trail recipe is in the page the skill's "What reaches you" links.
REACHES = ROOT / "docs" / "what-reaches-you.md"
README = ROOT / "README.md"


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A scratch DC_ROOT; nothing under the real one is touched."""
    r = tmp_path / "root"
    monkeypatch.setenv("DC_ROOT", str(r))
    return r


def run(*args):
    return CliRunner().invoke(main, list(args))


def zip_names(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as zf:
        return zf.namelist()


# ---- what ships ------------------------------------------------------------

def test_the_guide_trail_ships_exactly_its_three_files():
    # C4: no trail.py (its heard-maildir and mouth/audio readers), no webxdc.js
    assert sorted(p.name for p in TRAIL.iterdir() if not p.name.startswith(".")) == [
        "icon.png", "index.html", "manifest.toml"]


def test_the_manifest_names_the_app():
    manifest = tomllib.loads((TRAIL / "manifest.toml").read_text())
    assert manifest["name"] == "Guide Trail"


def png_chunks(data: bytes) -> list[bytes]:
    out, i = [], 8
    while i < len(data):
        n, = struct.unpack(">I", data[i:i + 4])
        out.append(data[i + 4:i + 8])
        i += 12 + n
    return out


def test_the_icon_is_a_square_png_carrying_no_text():
    # the spike's own icon (64x64); a PNG text chunk could carry a path or a name
    data = (TRAIL / "icon.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    w, h = struct.unpack(">II", data[16:24])
    assert w == h and w >= 64
    assert not {b"tEXt", b"zTXt", b"iTXt", b"eXIf"} & set(png_chunks(data))


def test_the_app_still_loads_the_runtime_script_it_does_not_ship():
    html = INDEX.read_text()
    assert '<script src="webxdc.js"></script>' in html


# ---- C3: payload strings through textContent only ---------------------------

# Every DOM door that parses a string as markup.
MARKUP_SINKS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "DOMParser",
                "createContextualFragment", "srcdoc", "eval(", "new Function")


@pytest.mark.parametrize("sink", MARKUP_SINKS)
def test_c3_the_app_never_parses_a_string_as_markup(sink):
    assert sink not in INDEX.read_text(), f"{sink} in {INDEX.name}: render payload strings with textContent"


def test_c3_text_reaches_the_page_through_textcontent():
    script = INDEX.read_text().split("<script>", 1)[1]
    assert "textContent" in script
    # every assignment into the page is a textContent one, or a fixed className
    for target in re.findall(r"\.(\w+)\s*=(?!=)", script):
        assert target in {"textContent", "className"}, f"an assignment to .{target} in the app's script"


def test_the_app_draws_roles_not_people():
    html = INDEX.read_text()
    assert ".user{" in html and ".agent{" in html
    assert "GUIDE TRAIL" in html
    # the role decides the colour; the label is the payload's name, else the role
    assert "who === 'agent' ? 'agent' : 'user'" in html
    assert "toUpperCase()" in html


# ---- nothing private in the shipped tree ------------------------------------
#
# These pins name no person, host or path: a list of the words to keep out
# would put those very words into the tree. Instead they hold the app to what
# it is allowed to say (its classes, ids, string literals and visible text),
# and look for the SHAPES a private word comes in (an address, a dotted host
# name, a home path). release-scan, with its private list, is the real gate.

def _script() -> str:
    """The app's script with its comments stripped."""
    script = INDEX.read_text().split("<script>", 1)[1].split("</script>", 1)[0]
    return re.sub(r"(?m)^\s*//.*$", "", script)


def test_the_app_styles_roles_and_parts_never_people():
    css = INDEX.read_text().split("<style>", 1)[1].split("</style>", 1)[0]
    assert set(re.findall(r"(?:^|[}\s,])\.([A-Za-z][\w-]*)\s*\{", css)) == {"user", "agent", "who", "cur"}
    assert set(re.findall(r"#([\w-]+)\s*\{", css)) == {"t", "log", "st"}


# A JS string literal in any of its three quotes: 'x', "x" or `x` (a template
# may span lines). A pin that read only one quote would let a name in by another.
LITERAL = re.compile(r"""(['"`])((?:\\.|(?!\1)[^\\])*)\1""")


def _literals(script: str) -> set[str]:
    return {body for _quote, body in LITERAL.findall(script)}


def test_the_literal_reader_sees_every_quote():
    assert _literals("""a('x'); b("y"); c(`z ${n}`); d('it\\'s');""") == {"x", "y", "z ${n}", "it\\'s"}


def test_the_app_script_says_only_its_own_fixed_strings():
    # every string literal the script holds: element names, ids, class names,
    # its role words, its status words. A name or a host would be a new one.
    literals = _literals(_script())
    assert literals == {"", "agent", "user", "div", "span", "who", "cur", "log", "st", "object", "\u2588",
                        " ", "realtime ", "realtime joined", "no realtime: "}, sorted(literals)


def test_the_app_page_shows_only_its_title_and_status():
    html = INDEX.read_text()
    body = re.sub(r"(?s)<style>.*?</style>|<script>.*?</script>|<!--.*?-->", "", html)
    shown = {t.strip() for t in re.findall(r">([^<]+)<", body) if t.strip()}
    assert shown == {"Guide Trail", "GUIDE TRAIL", "starting"}


def test_the_manifest_holds_only_the_name():
    assert tomllib.loads((TRAIL / "manifest.toml").read_text()) == {"name": "Guide Trail"}


ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*")
DOTTED_HOST = re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:net|com|org|io|dev|local|lan|internal)\b")
HOME_PATH = re.compile(r"~/|(?<![<\w.:])/[A-Za-z][\w.-]*/")
# C4: the spike's readers of the heard log, the mail tree and the mouth
DEAD_READER = re.compile(r"heard_|maildir|\.jsonl|mouth|\.wav\b")


@pytest.mark.parametrize("pattern", [ADDRESS, DOTTED_HOST, HOME_PATH, DEAD_READER], ids=lambda p: p.pattern[:24])
@pytest.mark.parametrize("name", ["index.html", "manifest.toml"])
def test_the_shipped_app_carries_no_address_host_home_path_or_dead_reader(name, pattern):
    text = (TRAIL / name).read_text()
    assert not pattern.findall(text), f"{name}: {pattern.findall(text)}"


@pytest.mark.parametrize("text", ["x@y.example", "see host-1.example.net", "~/.config", "/opt/app/x",
                                  "heard_2030-06-09.jsonl", "maildir"])
def test_the_shape_pins_would_catch_what_they_look_for(text):
    assert any(p.search(text) for p in (ADDRESS, DOTTED_HOST, HOME_PATH, DEAD_READER))


# ---- sessionphone app list ---------------------------------------------------

def test_app_list_names_the_guide_trail_and_the_session_view():
    for args in (["app"], ["app", "list"]):
        r = run(*args)
        assert r.exit_code == 0, r.output
        assert r.output.splitlines() == ["guide-trail", "session-view"]


def test_app_view_runs_the_shipped_follower_on_its_args(tmp_path):
    log = tmp_path / "session.jsonl"
    step = {"type": "assistant", "timestamp": "2026-12-21T02:00:00.000Z", "message": {"role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                         "input": {"command": "true", "description": "Check the bot is up"}}]}}
    log.write_text(json.dumps(step) + "\n", encoding="utf-8")
    r = run("app", "view", str(log), "--dry-run")
    assert r.exit_code == 0, r.output
    assert "Check the bot is up" in r.output


def test_the_session_view_page_ships_and_builds(tmp_path):
    out = apps.build("session-view", tmp_path / "v.xdc")
    import zipfile
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["index.html", "manifest.toml"]
        assert b"Session View" in z.read("manifest.toml")


def test_the_session_view_has_no_line_under_its_box_in_a_chat():
    """Only the preview beside a plain page says where it reads from; in a chat
    the line is gone, and its room with it."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    in_chat, _, preview = page.partition("if (window.webxdc) {")[2].partition("} else {")
    assert "setUpdateListener" in in_chat and "events.json" in preview   # the two halves are the ones meant
    assert "$('stale')" not in in_chat
    assert "Drawn from the session log" not in page
    assert preview.count("$('stale').textContent") == 2
    assert ".stale:empty { display: none; }" in page


def test_the_session_view_draws_no_message_box_in_a_chat():
    """The drawn box does nothing, and in the app it stood right over the real one
    (ask view-dead-box). The preview beside a plain page keeps it."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    in_chat, _, preview = page.partition("if (window.webxdc) {")[2].partition("} else {")
    assert page.count('<div class="box"') == 1
    assert "document.querySelector('.box').remove();" in in_chat
    assert "'.box'" not in preview


def test_the_session_view_keeps_its_end_in_sight_when_it_grows_shorter():
    """What the page does was measured in Chrome (the patch's notes); this holds the lines in place."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    watch = page.partition("new ResizeObserver(")[2].partition("}).observe($('main'));")[0]
    assert "- mainHeight < 80) main.scrollTop = main.scrollHeight;" in watch
    assert watch.index("main.scrollTop = main.scrollHeight") < watch.index("mainHeight = main.clientHeight")


def test_the_session_views_context_ring_stands_over_the_foot_where_no_words_are():
    """At the top it lay over the ends of his lines (ask ring-covers-words). Where it stands, and that it
    touches no words, was measured in Chrome (the patch's notes); this holds the lines in place."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    after_main = page.partition("</main>")[2]
    corner, _, _ = after_main.partition("<footer>")
    assert '<div class="corner">' in corner and 'id="ctx"' in corner and 'id="sheet"' in corner
    assert ".corner { position: relative; flex: none; height: 0; z-index: 3; }" in page
    assert page.replace(".ring-above .sheet { position: fixed;", "").count("position: fixed") == 0   # only under the app's own ring
    assert "20px 54px; }" in page   # room for the ring under a last line that is no answer
    assert ".stream:has(> :last-child > div.acts) { padding-bottom: 12px; }" in page


def test_the_session_view_leaves_its_ring_out_where_the_app_draws_one():
    """VoiceMode's iPhone app has the ring at the top of the chat (ask context-ring-places). The names the
    app calls, and that a page told nothing keeps its ring. What it
    draws was measured in Chromium (the patch's notes)."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    told = "document.documentElement.classList.toggle('ring-above', window.__ringAbove === true);"
    assert told in page and page.count("__ringAbove") == 1   # only the app sets it
    assert ".ring-above .ctx { display: none; }" in page
    assert ".ring-above .stream { padding-bottom: 12px; }" in page   # and no room is kept for it
    assert ".ring-above .sheet { position: fixed; bottom: auto; top: calc(8px + env(safe-area-inset-top)); }" in page   # under that ring
    assert "window.__openContext = turn => sheet(!(turn && $('sheet').classList.contains('on')));" in page
    assert page.index(told) < page.index("window.__ringMoved();\n")   # an app that spoke before the page came


def test_the_session_views_play_button_goes_out_when_a_read_aloud_is_cut_off():
    """`speechSynthesis.cancel()` fires `error`, never `end` (probed on iOS 27.3, ask
    play-stays-lit). What the page does was measured in Chrome (the patch's notes)."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert "u.onend = u.onerror = () => { if (act.reading === u) act.classList.remove('on'); };" in page
    assert "act.reading = u; act.classList.add('on'); speechSynthesis.speak(u);" in page


def test_the_session_view_draws_the_last_three_sessions_and_holds_a_bulk():
    """One app a seat grows for days (ask one-session-view). What the page does, and how long an open
    of 5,000 updates takes, was measured in Chromium (the patch's notes); this holds the lines in place."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert "const SHOWN = 3;" in page
    take = page.partition("function take(e) {")[2].partition("\n}\n")[0]
    assert "if (e.type === 'session') {" in take
    assert "if (H.ready) add(e);" in take       # before the old updates are in, nothing is drawn
    in_chat = page.partition("if (window.webxdc) {")[2].partition("} else {")[0]
    assert "const BULK = 20;" in in_chat
    assert "behind = (u.max_serial || 0) - (u.serial || 0);" in in_chat
    assert in_chat.index("if (behind >= BULK) hold();") < in_chat.index("takeKept(u.payload);")
    assert "const settle = () => { if (asked && behind <= 0) ready(); };" in in_chat
    assert "Promise.resolve(all).then(then, then);" in in_chat
    hold = page.partition("function hold() {")[2].partition("\n}\n")[0]
    assert "H.ready = false;" in hold and "$('stream').textContent = '';" in hold
    # a reader who has gone up the page keeps his place: the hold is for a page at its end
    at_end = "if (!H.ready || main.scrollHeight - main.scrollTop - main.clientHeight >= 80) return;"
    assert hold.index(at_end) < hold.index("H.ready = false;")
    # and an event that cannot be drawn leaves the others on the page
    assert "for (const e of s.events) try { add(e, f); } catch (x) {}" in page


def test_the_session_view_says_when_it_is_older_than_what_it_draws():
    """The VoiceMode app will bring this page, so an app that was not updated meets a newer agent. What the
    page does was looked at in Chromium (the patch's notes); this holds the lines in place."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert '<p class="newer" id="newer" hidden>Update VoiceMode to see all of this session.</p></main>' in page
    kept = page.partition("function takeKept(p) {")[2].partition("\n}\n")[0]
    assert "if (p.v > V) $('newer').hidden = false;" in kept and "append(p.events || []);" in kept
    from sessionphone.view import follower
    sent = pathlib.Path(follower.__file__).read_text(encoding="utf-8")
    assert "const V = 1;" in page and '{"kind": "events-state", "v": 1,' in sent    # the two go up together


def test_the_session_view_does_not_say_that_a_session_that_moved_in_started_again():
    """It came here from another app, whole: `at` is its one start."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert "(H.all[0] === s || s.moved ? 'Started ' : 'Started again ')" in page
    assert "moved: e.moved === true" in page


MARKDOWN_JS = """
const page = require('fs').readFileSync(process.argv[2], 'utf8');
const from = page.indexOf('const esc ='), to = page.indexOf('const clock =');
const markdown = new Function(page.slice(from, to) + '; return markdown;')();
const out = {};
for (const [k, v] of Object.entries(JSON.parse(process.argv[3]))) out[k] = markdown(v);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_session_view_draws_a_markdown_table_as_a_table(tmp_path):
    """The Session view ran a reply's table together as one paragraph
    of pipes and dashes (ask session-view-tables). This runs the page's own markdown()."""
    (tmp_path / "run.js").write_text(MARKDOWN_JS)
    texts = {
        "his": "I simulated a caller:\n\n| Library version | Follows the caller | Call |\n|---|---|---|\n"
               "| The one we use now | after 1 second | stays up |\n| The new one | never | drops |\n\nAfter.",
        "bare": "Name | Left\n:-- | --:\n`a\\|b` | **2** | spare\nshort",
        "no_table": "a | b\n---\nand c | d\n\nyes | no",
        "after_words": "Like so:\n| a | b |\n| :-: | - |\n| <b> | 2 |",
        "in_a_fence": "```\n| a | b |\n|---|---|\n| 1 | 2 |\n```",
    }
    page = apps.APPS_DIR / "session-view" / "index.html"
    r = subprocess.run(["node", str(tmp_path / "run.js"), str(page), json.dumps(texts)], capture_output=True,
                       text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["his"] == (
        '<p>I simulated a caller:</p><div class="tbl"><table><thead><tr><th>Library version</th>'
        "<th>Follows the caller</th><th>Call</th></tr></thead><tbody>"
        "<tr><td>The one we use now</td><td>after 1 second</td><td>stays up</td></tr>"
        "<tr><td>The new one</td><td>never</td><td>drops</td></tr></tbody></table></div><p>After.</p>")
    # no pipes at the ends; the dash row sets the side; \\| is a pipe in a cell; a row is cut or
    # filled to the header's width; a line with no pipe ends the table
    assert got["bare"] == (
        '<div class="tbl"><table><thead><tr><th>Name</th><th class="r">Left</th></tr></thead><tbody>'
        '<tr><td><code>a|b</code></td><td class="r"><strong>2</strong></td></tr></tbody></table></div><p>short</p>')
    assert "<table" not in got["no_table"] and "a | b" in got["no_table"]
    assert got["after_words"] == (
        '<p>Like so:</p><div class="tbl"><table><thead><tr><th class="c">a</th><th>b</th></tr></thead><tbody>'
        '<tr><td class="c">&lt;b&gt;</td><td>2</td></tr></tbody></table></div>')
    assert got["in_a_fence"] == "<pre><code>| a | b |\n|---|---|\n| 1 | 2 |</code></pre>"   # as written


def test_the_session_views_wide_table_scrolls_in_its_own_box():
    """How it looks was seen in Chrome at a phone's width (the patch's notes); this holds the lines."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert ".reply .tbl { overflow-x: auto; margin: 0 0 14px; }" in page
    assert ".reply table { border-collapse: collapse; overflow-wrap: normal;" in page


def test_the_session_view_tells_the_browser_its_look():
    """On a dark page the browser drew its own light scroll bar: white down the right edge on a Mac
    that always shows them, and the ring ran into it."""
    page = (apps.APPS_DIR / "session-view" / "index.html").read_text(encoding="utf-8")
    assert ":root { color-scheme: light; }" in page
    assert ':root[data-theme="seal"] { color-scheme: dark; }' in page
    assert "main { scrollbar-width: thin; scrollbar-color: var(--line) transparent; }" in page


def test_names_skips_a_directory_with_no_index(tmp_path, monkeypatch):
    (tmp_path / "half").mkdir()
    (tmp_path / "whole").mkdir()
    (tmp_path / "whole" / "index.html").write_text("<p>")
    monkeypatch.setattr(apps, "APPS_DIR", tmp_path)
    assert apps.names() == ["whole"]


# ---- sessionphone app build --------------------------------------------------

def test_build_writes_the_xdc_under_the_root_and_prints_its_path(root):
    r = run("app", "build", "guide-trail")
    assert r.exit_code == 0, r.output
    out = root / "apps" / "guide-trail.xdc"
    assert r.output == f"{out}\n"
    assert zip_names(out) == ["icon.png", "index.html", "manifest.toml"]


def test_build_makes_a_missing_root_private(root):
    assert not root.exists()
    assert run("app", "build", "guide-trail").exit_code == 0
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_build_honours_dash_o(root, tmp_path):
    out = tmp_path / "elsewhere" / "trail.xdc"
    r = run("app", "build", "guide-trail", "-o", str(out))
    assert r.exit_code == 0, r.output
    assert r.output == f"{out}\n"
    assert out.is_file()
    assert not root.exists()     # -o writes nothing under the root


def test_build_has_index_html_and_the_manifest_at_the_zip_root(tmp_path):
    out = apps.build("guide-trail", tmp_path / "a.xdc")
    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert "index.html" in names and "manifest.toml" in names
        assert all("/" not in n for n in names)
        assert zf.read("index.html") == INDEX.read_bytes()
        assert zf.testzip() is None


def test_build_is_byte_identical_across_builds(tmp_path):
    a = apps.build("guide-trail", tmp_path / "a.xdc")
    b = apps.build("guide-trail", tmp_path / "b.xdc")
    assert a.read_bytes() == b.read_bytes()


def test_build_does_not_depend_on_file_times(tmp_path, monkeypatch):
    tree = tmp_path / "apps"
    shutil.copytree(TRAIL, tree / "guide-trail")
    monkeypatch.setattr(apps, "APPS_DIR", tree)
    first = apps.build("guide-trail", tmp_path / "1.xdc").read_bytes()
    import os
    for p in (tree / "guide-trail").iterdir():
        os.utime(p, (1_907_238_896, 1_907_238_896))
        p.chmod(0o600)
    assert apps.build("guide-trail", tmp_path / "2.xdc").read_bytes() == first


def test_build_never_ships_webxdc_js_or_hidden_files(tmp_path, monkeypatch):
    tree = tmp_path / "apps"
    app = tree / "demo"
    (app / "img").mkdir(parents=True)
    (app / "index.html").write_text("<p>")
    (app / "webxdc.js").write_text("// the runtime's")
    (app / ".DS_Store").write_bytes(b"\0")
    (app / "img" / "a.png").write_bytes(b"png")
    (app / "__pycache__").mkdir()
    (app / "__pycache__" / "x.pyc").write_bytes(b"\0")
    monkeypatch.setattr(apps, "APPS_DIR", tree)
    names = zip_names(apps.build("demo", tmp_path / "demo.xdc"))
    assert names == ["img/a.png", "index.html"]


def test_build_entries_are_plain_files_with_one_mode_and_time(tmp_path):
    with zipfile.ZipFile(apps.build("guide-trail", tmp_path / "a.xdc")) as zf:
        for info in zf.infolist():
            assert info.date_time == apps.EPOCH
            assert stat.S_IMODE(info.external_attr >> 16) == 0o644
            assert stat.S_ISREG(info.external_attr >> 16)


def test_build_replaces_an_old_file_and_leaves_no_temp(tmp_path):
    out = tmp_path / "a.xdc"
    out.write_bytes(b"stale")
    apps.build("guide-trail", out)
    assert out.read_bytes()[:2] == b"PK"
    assert [p.name for p in tmp_path.iterdir()] == ["a.xdc"]


def test_build_of_an_unknown_app_exits_2_naming_the_apps(root):
    r = run("app", "build", "nope")
    assert r.exit_code == 2
    assert "no app 'nope'" in r.output and "guide-trail" in r.output
    assert not root.exists()


def test_a_failed_write_leaves_no_temp_and_exits_1(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(apps.zipfile.ZipFile, "writestr", boom)
    r = run("app", "build", "guide-trail", "-o", str(tmp_path / "a.xdc"))
    assert r.exit_code == 1
    assert "disk full" in r.output
    assert list(tmp_path.iterdir()) == []


def test_app_help_names_the_send_recipe():
    r = run("app", "build", "--help")
    assert r.exit_code == 0
    assert "dc-send-file" in r.output


# ---- the docs ----------------------------------------------------------------

def test_skill_has_the_send_then_feed_recipe():
    text = REACHES.read_text()
    assert "sessionphone app build guide-trail" in text
    send = text.index("dc-send-file")
    assert "dc-xdc-realtime --feed" in text[send:]


def test_readme_documents_the_app_and_its_icon():
    text = README.read_text()
    assert "sessionphone app build guide-trail" in text
    assert "sessionphone app list" in text
    assert "icon.png" in text
