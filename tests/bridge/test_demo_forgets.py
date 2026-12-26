"""What core keeps of a stranger past his chat and his contact, and no call of
core's deletes: a demo's start empties it, before core is started
(bridge/demo.py, empty_left).
"""
import sqlite3

import pytest
from deltachat_rpc_client import Rpc
from test_demo_profile import ADDRESS, FakeAccount, files, logged, started  # noqa: F401 - pytest puts this folder on the path

from sessionphone.bridge import bot, demo

LONG = "https://x.example/" + "a" * 100_000     # a relay address of his own writing: his mail's size


def database(folder, but=(), rows=40):
    """A core's database in FOLDER, as core sets it up, with ROWS of a
    stranger's in each of the three tables, and one of the demo's own key."""
    folder.mkdir(parents=True)
    path = folder / "dc.db"
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("PRAGMA auto_vacuum=INCREMENTAL")
    c.execute("PRAGMA journal_mode=WAL")
    for sql in ("CREATE TABLE keypairs (id INTEGER PRIMARY KEY, private_key)",
                "CREATE TABLE iroh_gossip_peers (msg_id INTEGER, topic BLOB, public_key BLOB, relay_server TEXT)",
                "CREATE TABLE gossip_timestamp (chat_id INTEGER, fingerprint TEXT, timestamp INTEGER)",
                "CREATE TABLE public_keys (id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT, public_key BLOB)"):
        if sql.split()[2] not in but:
            c.execute(sql)
    c.execute("INSERT INTO keypairs VALUES (1, 'the demo''s own')")
    for i in range(rows):
        for table, row in (("iroh_gossip_peers", (12, b"t", bytes([i]), LONG)),
                           ("gossip_timestamp", (12, f"F{i}", 5)), ("public_keys", (i, f"F{i}", ADDRESS.encode()))):
            if table not in but:
                c.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", row)
    c.close()
    return path


def held(path, table):
    c = sqlite3.connect(path)
    try:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def test_a_start_empties_the_three_tables_and_gives_the_room_back(tmp_path, logged):  # noqa: F811
    path = database(tmp_path / "ab-12")
    before = path.stat().st_size
    assert before > 4_000_000
    assert demo.empty_left(tmp_path, logged.append) is None
    assert [held(path, t) for t in demo.LEFT_TABLES] == [0, 0, 0]
    assert held(path, "keypairs") == 1, "the demo's own key is what makes it the same demo"
    room = sum(f.stat().st_size for f in path.parent.iterdir())
    assert room < before / 50, f"{room} bytes are left of {before}: a full volume would stay full"
    assert ADDRESS.encode() not in b"".join(f.read_bytes() for f in path.parent.iterdir())
    assert logged == ["DEMO: emptied 120 row(s) core keeps of strangers when their chats are gone"]


def test_a_table_core_no_longer_has_is_said_and_the_others_are_emptied(tmp_path, logged):  # noqa: F811
    path = database(tmp_path / "ab", but=("gossip_timestamp",))
    assert demo.empty_left(tmp_path, logged.append) is None
    assert held(path, "iroh_gossip_peers") == held(path, "public_keys") == 0
    assert logged[-1].startswith("WARNING") and "no table gossip_timestamp now" in logged[-1]


def test_a_demo_with_no_account_yet_has_nothing_to_empty(tmp_path, logged):  # noqa: F811
    assert demo.empty_left(tmp_path / "none", logged.append) is None and logged == []


def test_a_database_that_cannot_be_read_refuses_and_names_nothing_in_it(tmp_path, logged):  # noqa: F811
    (tmp_path / "ab").mkdir()
    (tmp_path / "ab" / "dc.db").write_text(ADDRESS * 40)
    why = demo.empty_left(tmp_path, logged.append)
    assert "DatabaseError" in why and ADDRESS not in why and logged == []


def test_main_empties_them_before_core_is_started(tmp_path, monkeypatch, logged):  # noqa: F811
    started(tmp_path, monkeypatch, logged, FakeAccount(), arrive=[])
    path = database(bot.dc_env.home_dir() / "accounts" / "ab")
    seen = []

    class Core:
        def __init__(self, **kw):
            seen.append([held(path, t) for t in demo.LEFT_TABLES])
            raise KeyboardInterrupt     # far enough
    monkeypatch.setattr(bot, "Rpc", Core)
    with pytest.raises(KeyboardInterrupt):
        demo.main(bot)
    assert seen == [[0, 0, 0]]


def test_main_refuses_when_it_cannot_and_starts_no_core(tmp_path, monkeypatch, logged, capsys):  # noqa: F811
    a = FakeAccount()
    started(tmp_path, monkeypatch, logged, a, arrive=[])
    folder = bot.dc_env.home_dir() / "accounts" / "ab"
    folder.mkdir(parents=True)
    (folder / "dc.db").write_text("no database" * 90)
    monkeypatch.setattr(bot, "Rpc", lambda **kw: pytest.fail("core was started"))
    with pytest.raises(SystemExit) as got:
        demo.main(bot)
    assert got.value.code == 2 and a.online == []
    assert "could not empty what core keeps of strangers" in capsys.readouterr().err


def test_the_core_we_run_has_the_three_tables(tmp_path, logged):  # noqa: F811
    """A core that moves one of them would leave the start emptying nothing."""
    path, *_ = bot.server_choice()
    with Rpc(accounts_dir=str(tmp_path / "accounts"), rpc_server_path=path) as rpc:
        rpc.add_account()
    db, = (tmp_path / "accounts").glob("*/dc.db")
    c = sqlite3.connect(db)
    have = {n for n, in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(demo.LEFT_TABLES) <= have
    assert c.execute("PRAGMA auto_vacuum").fetchone() == (2,), "or no room is given back"
    c.close()
    assert demo.empty_left(tmp_path / "accounts", logged.append) is None
    assert logged == ["DEMO: emptied 0 row(s) core keeps of strangers when their chats are gone"]
