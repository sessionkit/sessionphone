"""What the agent is doing, as each kept update tells it: the line under its name in the app."""
import datetime
import json
import re
import types

import pytest
from test_view_follower import (  # noqa: F401 - _own_home is the autouse home of that file
    TS,
    _own_home,
    append,
    human,
    late_bot,
    make,
    result,
    run,
    step,
)

from sessionphone.view import follower


def said(text, stop="end_turn"):
    return {"type": "assistant", "timestamp": TS, "message": {
        "role": "assistant", "stop_reason": stop, "content": [{"type": "text", "text": text}]}}


def typed(text, **more):
    return {"type": "user", "timestamp": TS, "message": {"role": "user", "content": text}, **more}


OVER = {"type": "system", "subtype": "turn_duration", "timestamp": TS}
NOTICE = typed("<task-notification>\n<task-id>abc</task-id>")
BROKEN_OFF = [{"type": "text", "text": "[Request interrupted by user for tool use]"}]


@pytest.mark.parametrize("record, turn", [
    (human("go on"), True),
    (NOTICE, True),
    (result("done"), True),
    (step("looking"), True),
    (said("wait, one more", stop="tool_use"), True),
    (said("cut", stop="max_tokens"), True),
    (said("all done"), False),
    (said("no", stop="refusal"), False),
    (OVER, False),
    (typed(BROKEN_OFF), False),
    ({"type": "system", "subtype": "stop_hook_summary"}, None),
    (typed("<system-reminder>\nabout that", isMeta=True), None),
    (typed("<command-name>/context</command-name>"), None),
    (typed("<local-command-stdout>42</local-command-stdout>"), None),
    (dict(said("another agent's last word"), isSidechain=True), None),
    (typed("This session is being continued from", isCompactSummary=True), None),
    ({"type": "assistant", "message": None}, True),
    ({"type": "user", "message": {"content": []}}, True),
    (None, None),
    ([1], None),
])
def test_what_a_record_says_of_a_turn(record, turn):
    assert follower.turn_of(record) is turn


def bare(doing):
    """With no hour, that every one of them has."""
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", doing["t"])
    return {k: v for k, v in doing.items() if k != "t"}


def doings(sender):
    return [(len(p["events"]), bare(p["doing"])) for _t, _m, p, _s in sender.updates]


def test_each_says_when_it_was_so_and_not_when_the_event_was(tmp_path):
    fol, sender, clock, log = make(tmp_path, [step("a")])
    fol.wall = lambda: 1e9 + clock.t
    began = clock.t
    run(fol, clock, 3)
    append(log, [OVER])
    run(fol, clock, 60)
    hours = [datetime.datetime.fromisoformat(p["doing"]["t"]).timestamp() - 1e9 - began
             for _t, _m, p, _s in sender.updates]
    assert 0 <= hours[0] < 4 and fol.REST_S <= hours[1] - hours[0] < 3 + fol.REST_S + 1


def test_with_no_event_there_is_no_number(tmp_path):
    fol, sender, clock, log = make(tmp_path, [step("a")])
    fol.window = lambda: 37
    run(fol, clock, 3)
    append(log, [OVER])
    run(fol, clock, 60)
    assert [p.get("context_pct") for _t, _m, p, _s in sender.updates] == [37, None]


def test_a_working_agent_is_told_with_the_title_of_its_ask(tmp_path):
    fol, sender, clock, _log = make(tmp_path, [step("a")])
    fol.ask = lambda: "Build the page\n"
    run(fol, clock, 3)
    assert doings(sender) == [(1, {"now": "working", "ask": "Build the page"})]


def test_with_no_ask_it_is_only_working(tmp_path):
    fol, sender, clock, _log = make(tmp_path, [step("a")])
    fol.ask = lambda: None
    run(fol, clock, 3)
    assert doings(sender) == [(1, {"now": "working"})]


def test_the_last_answer_says_ready_itself(tmp_path):
    """And the mark that follows it in the log sends nothing more."""
    fol, sender, clock, log = make(tmp_path, [step("a")])
    fol.ask = lambda: "Build the page"
    run(fol, clock, 3)
    append(log, [said("done"), OVER])
    run(fol, clock, 60)
    assert doings(sender)[1:] == [(1, {"now": "ready"})]


def test_a_long_tool_is_still_work(tmp_path):
    """Twenty minutes with no line in the log: the turn is not over."""
    fol, sender, clock, _log = make(tmp_path, [step("the whole suite")])
    fol.wall = lambda: 1e10     # the log is old
    run(fol, clock, 1200)
    assert fol.working_line() is None and fol.now() == "working"
    assert len(sender.updates) == 1


def test_a_turn_that_ends_without_a_word_is_told_once(tmp_path):
    fol, sender, clock, log = make(tmp_path, [step("a")])
    run(fol, clock, 3)
    ended = clock.t
    append(log, [OVER])
    run(fol, clock, 60)
    assert doings(sender)[1:] == [(0, {"now": "ready"})]
    when, _m, payload, line = sender.updates[1]
    assert fol.REST_S <= when - ended < fol.REST_S + 1
    assert payload["seq"] > sender.updates[0][2]["seq"] and line == ""


def test_a_short_turn_with_no_words_sends_nothing(tmp_path):
    fol, sender, clock, log = make(tmp_path, [said("hello")])
    run(fol, clock, 10)
    append(log, [NOTICE])
    run(fol, clock, 3)
    append(log, [OVER])
    run(fol, clock, 60)
    assert doings(sender) == [(1, {"now": "ready"})]


def test_nothing_is_told_before_the_first_event(tmp_path):
    fol, sender, clock, _log = make(tmp_path)
    run(fol, clock, 60)
    assert fol.now() == "working" and sender.updates == []


def test_the_end_says_the_session_is_over(tmp_path):
    fol, sender, clock, _log = make(tmp_path, [said("hello")])
    run(fol, clock, 3)
    fol.finish()
    assert doings(sender) == [(1, {"now": "ready"}), (0, {"now": "ended"})]


def test_the_last_events_carry_the_end(tmp_path):
    fol, sender, clock, log = make(tmp_path, [said("hello")])
    run(fol, clock, 3)
    append(log, [said("goodbye")])
    fol.finish()
    assert doings(sender)[1:] == [(1, {"now": "ended"})]


def test_a_silent_bot_is_asked_once_for_the_end(tmp_path):
    fol, sender, clock, _log = make(tmp_path, [said("hello")])
    run(fol, clock, 3)
    tried = late_bot(sender, 99)
    fol.finish()
    assert len(tried) == 1 and fol.unheard


def test_a_run_after_the_end_says_what_is_so_again(tmp_path):
    """The view was stopped and started; the session never ended."""
    fol, _sender, clock, _log = make(tmp_path, [said("hello")])
    run(fol, clock, 3)
    fol.finish()
    sender = type(fol.sender)(clock)
    again = follower.Follower(fol.log_path, fol.state_dir, sender, fol.channels_file, fol.channel, fol.title,
                              clock=clock, wall=fol.wall)
    run(again, clock, 10)
    assert doings(sender) == [(0, {"now": "ready"})]


def test_another_app_is_told_anew(tmp_path):
    fol, sender, clock, _log = make(tmp_path, [said("hello")])
    run(fol, clock, 3)
    fol.state["apps"]["902"] = {"place": fol.state["lines"]}    # it has had every event
    fol.turn_to(902)
    run(fol, clock, 10)
    assert [(m, len(p["events"]), bare(p["doing"])) for _t, m, p, _s in sender.updates[1:]] == [(902, 0, {"now": "ready"})]


def test_the_title_is_asked_now_and_then(tmp_path):
    fol, _sender, clock, _log = make(tmp_path, [step("a")])
    asked = []
    fol.ask = lambda: asked.append(clock.t) or f"title {len(asked)}"
    fol.read()
    for _ in range(4):
        fol.doing()
        clock.t += fol.ASK_S / 2
    assert len(asked) == 2 and fol.doing()["ask"] == "title 3"


def test_the_title_is_plain_and_scrubbed():
    key = "sk-" + "a1" * 12
    assert follower.title_line(f"  Try {key}\n\x1b[31m now\t") == "Try [removed] [31m now"
    assert follower.title_line("Plan 👨\u200d👩\u200d👧 trip") == "Plan 👨\u200d👩\u200d👧 trip"
    assert follower.title_line("x" * 300) == "x" * follower.TITLE_MAX + "..."
    assert follower.title_line(" \n") is None and follower.title_line(None) is None


def tools(monkeypatch, rows, title="Build $(it) #{pane_id}\n", rc=0):
    ran = []

    def fake(argv, **_kw):
        ran.append(list(argv))
        if argv[0] == "session":
            return types.SimpleNamespace(returncode=0, stdout=rows if isinstance(rows, str) else json.dumps(rows))
        return types.SimpleNamespace(returncode=rc, stdout=title)
    monkeypatch.setattr(follower.subprocess, "run", fake)
    return ran


ROWS = [{"session_id": "other", "tmux_socket": "default", "tmux_pane": "%1"},
        {"session_id": "mine", "tmux_socket": "work", "tmux_pane": "%7"}]


def test_the_title_comes_from_this_sessions_own_pane(monkeypatch):
    ran = tools(monkeypatch, ROWS)
    ask = follower.ask_title("mine")
    assert ask() == ask() == "Build $(it) #{pane_id}\n"         # as data: nothing expands it
    assert ran[1] == ["tmux", "-L", "work", "show-options", "-p", "-v", "-t", "%7", "@ask_title"]
    assert [a[0] for a in ran] == ["session", "tmux", "tmux"]   # the pane is looked up once


def test_a_realms_server_is_named_by_its_path(monkeypatch):
    ran = tools(monkeypatch, [{"session_id": "mine", "tmux_socket": "/run/realm/tmux", "tmux_pane": "%7"}])
    follower.ask_title("mine")()
    assert ran[1][:3] == ["tmux", "-S", "/run/realm/tmux"]


def test_a_compaction_after_a_turn_is_no_turn(tmp_path):
    fol, sender, clock, log = make(tmp_path, [said("done"), OVER])
    run(fol, clock, 3)
    append(log, [typed("This session is being continued from", isCompactSummary=True)])
    run(fol, clock, 60)
    assert fol.now() == "ready" and doings(sender) == [(1, {"now": "ready"})]


@pytest.mark.parametrize("rows", ["", "no json", [], [{"session_id": "mine"}],
                                  [{"session_id": "mine", "tmux_socket": None, "tmux_pane": None}]])
def test_no_pane_no_title(monkeypatch, rows):
    ran = tools(monkeypatch, rows)
    assert not follower.ask_title("mine")()
    assert all(a[0] == "session" for a in ran)


def test_a_pane_with_no_ask_has_no_title(monkeypatch):
    tools(monkeypatch, ROWS, title="", rc=1)
    assert follower.title_line(follower.ask_title("mine")()) is None
