"""Turn a Claude Code session log into the events the session view draws.

    extract.py SESSION.jsonl [-o events.json] [--watch SECONDS]

Summaries only: a step is its tool and one line (a command's own
description, a file's name). No command text and no output leaves the
log. What the agent said aloud (`mouth say "..."`) becomes a `spoken`
event. Reads the log, writes one JSON file, sends nothing.
"""
import argparse
import json
import os
import re
import sys
import time

SAY = re.compile(r'mouth say\b[^"\n]*"((?:[^"\\]|\\.)*)"')
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
WINDOW = 1_000_000
# What the user said, as a hook carried it: a heard line, or a line typed in chat.
# Every line of the mail is behind "> " and its subject in quotes, or, from an
# older pager, neither.
HEARD = re.compile(r"^\[heard[^\]]*\][^\n]*\n(?:\[(?:UNVERIFIED|ON A CALL)[^\n]*\n)?"
                   r"(?P<mark>> )?\((?P<where>[^)]*)\) (?P<words>.*?)\n(?(mark)>)\n(?(mark)> )---",
                   re.DOTALL | re.MULTILINE)
CHAT = re.compile(r"^\[mail\] \S+ \S+-chat \"?\[private [^\]]*\] [^\n]*\n(?P<mark>> )?(?P<words>.*?)\n(?(mark)>)\n"
                  r"(?(mark)> )---\n(?(mark)> )chat:[^\n]*\n(?(mark)> )from: (?!call)", re.DOTALL | re.MULTILINE)
TASK_ID = re.compile(r"(?:ID|id|task-id)[:=>\s]+([a-z0-9]{6,12})\b")
DONE = re.compile(r"<task-id>([a-z0-9]+)</task-id>.*?<status>(\w+)</status>", re.DOTALL)


def words_of(m):
    """The words a HEARD or CHAT match holds, without the pager's marks."""
    words = m["words"]
    return (re.sub(r"\n> ?", "\n", words) if m["mark"] else words).strip()


def step_of(block):
    """One tool call as {kind, label}: what it was, never what it printed."""
    name = block.get("name", "")
    inp = block.get("input") or {}
    if name == "Bash":
        return {"kind": "command", "label": inp.get("description") or "Ran a command"}
    if name == "Read":
        return {"kind": "read", "label": "Read " + os.path.basename(inp.get("file_path", "a file"))}
    if name in ("Edit", "Write", "NotebookEdit"):
        return {"kind": "edit", "label": name + " " + os.path.basename(inp.get("file_path", "a file"))}
    if name == "Agent":
        return {"kind": "agent", "label": "Agent: " + (inp.get("description") or "a task")}
    if name == "Skill":
        return {"kind": "tool", "label": "Skill: " + str(inp.get("skill", ""))}
    return {"kind": "tool", "label": name or "Used a tool"}


def summary(items):
    """'Ran 3 commands, read 2 files', in the order the kinds first came."""
    words = {
        "command": ("ran a command", "ran {} commands"),
        "read": ("read a file", "read {} files"),
        "edit": ("edited a file", "edited {} files"),
        "agent": ("started an agent", "started {} agents"),
        "tool": ("used a tool", "used {} tools"),
    }
    order, count = [], {}
    for it in items:
        k = it["kind"]
        if k not in count:
            order.append(k)
        count[k] = count.get(k, 0) + 1
    parts = [words[k][0] if count[k] == 1 else words[k][1].format(count[k]) for k in order]
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def prompt_of(text):
    """A typed prompt's own words, or None for a notice the harness wrote."""
    notices = ("[SYSTEM NOTIFICATION", "<task-notification>", "<local-command", "<command-name>")
    if any(n in text for n in notices):
        return None
    text = REMINDER.sub("", text).strip()
    if not text or text.startswith("Voice: AVAILABLE"):
        return None
    return text


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict))
    return ""


def events_of(path):
    events, steps, title, used, last_type = [], None, "", None, None
    tasks, by_use = {}, {}  # running tasks: id -> {label, t}; tool_use id -> its row

    def close_steps():
        nonlocal steps
        if steps:
            steps["summary"] = summary(steps["items"])
            events.append(steps)
        steps = None

    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = d.get("type")
            if kind == "custom-title":
                title = d.get("customTitle") or title
                continue
            if d.get("isSidechain"):
                continue
            if kind == "queue-operation":
                # a background task's end notice: <task-id> with a <status>
                for tid, status in DONE.findall(d.get("content") or ""):
                    tasks.pop(tid, None)
                continue
            if kind == "attachment":
                att = d.get("attachment") or {}
                if att.get("type") == "hook_additional_context":
                    for chunk in att.get("content") or []:
                        for m in HEARD.finditer(chunk):
                            close_steps()
                            events.append({"type": "heard", "t": d.get("timestamp", ""),
                                           "where": m["where"], "text": words_of(m)})
                        for m in CHAT.finditer(chunk):
                            close_steps()
                            events.append({"type": "heard", "t": d.get("timestamp", ""),
                                           "where": "in chat", "text": words_of(m)})
                continue
            if kind not in ("user", "assistant"):
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            ts = d.get("timestamp", "")
            for tid, status in DONE.findall(text_of(content)) if kind == "user" else ():
                tasks.pop(tid, None)
            if kind == "user" and isinstance(content, str):
                words = prompt_of(content)
                close_steps()
                last_type = "prompt"
                if words:
                    events.append({"type": "prompt", "t": ts, "text": words})
                continue
            if not isinstance(content, list):
                continue
            usage = msg.get("usage") or {}
            if usage:
                used = sum(usage.get(k) or 0 for k in (
                    "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            for block in content:
                bt = block.get("type")
                if bt == "text" and kind == "assistant":
                    text = (block.get("text") or "").strip()
                    if text and text != "No response requested.":
                        close_steps()
                        events.append({"type": "reply", "t": ts, "text": text})
                        last_type = "reply"
                elif bt == "tool_use":
                    if steps is None:
                        steps = {"type": "steps", "t": ts, "items": []}
                    steps["items"].append(step_of(block))
                    inp = block.get("input") or {}
                    fp = inp.get("file_path", "")
                    if block.get("name") == "Read" and fp.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
                        # an image I looked at: its name only; the picture comes on a tap, live
                        close_steps()
                        events.append({"type": "image", "t": ts, "name": os.path.basename(fp)})
                        continue
                    if inp.get("run_in_background") or block.get("name") == "Monitor":
                        by_use[block.get("id")] = {"label": steps["items"][-1]["label"], "t": ts}
                    last_type = "step"
                    command = (block.get("input") or {}).get("command", "")
                    if block.get("name") == "Bash" and "mouth say" in command:
                        for said in SAY.findall(command):
                            if len(said) > 300 and "--long" not in command:
                                continue  # mouth refuses a line over 300: never said
                            close_steps()
                            events.append({"type": "spoken", "t": ts, "by": block.get("id"),
                                           "text": said.replace('\\"', '"')})
                elif bt == "tool_result":
                    last_type = "step"
                    row = by_use.pop(block.get("tool_use_id"), None)
                    m = TASK_ID.search(text_of(block.get("content")))
                    if row and m and not block.get("is_error"):
                        tasks[m.group(1)] = row
                    if block.get("is_error"):
                        # a refused say was never heard: take its lines back out
                        events[:] = [e for e in events
                                     if e.get("by") != block.get("tool_use_id")]
    working = last_type in ("step", "prompt") and time.time() - os.path.getmtime(path) < 90
    live = None
    if working:
        live = steps["items"][-1]["label"] if steps else "Thinking"
    close_steps()
    return {
        "title": title or os.path.basename(path)[:8],
        "context_pct": round(100 * used / WINDOW) if used else None,
        "live": live,
        "tasks": [dict(v, id=k) for k, v in tasks.items()],
        "made": time.strftime("%H:%M:%S"),
        "events": events,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("log")
    ap.add_argument("-o", "--out", default="events.json")
    ap.add_argument("--watch", type=float, default=0, metavar="SECONDS",
                    help="write again whenever the log grows, checking this often")
    a = ap.parse_args()
    seen = None
    while True:
        stamp = (os.path.getmtime(a.log), os.path.getsize(a.log))
        if stamp != seen or a.watch:
            data = events_of(a.log)
            tmp = a.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, a.out)
            if stamp != seen and not a.watch:
                print(f"{len(data['events'])} events -> {a.out}", file=sys.stderr)
            seen = stamp
        if not a.watch:
            return
        time.sleep(a.watch)


if __name__ == "__main__":
    main()
