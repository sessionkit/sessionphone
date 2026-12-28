# Mini apps: build one, send it into a chat, feed it

A webxdc mini app is a `.xdc` file sent into a chat. It runs inside the
messenger, in the chat it was sent to. sessionphone ships one, the Guide
Trail: a black page that shows a conversation as it is spoken, both sides:
the owner's words and this agent's replies.
You build it, send it with `dc-send-file`, read its message id off the ack,
then feed it. The [sessionphone skill][skill] keeps the short form.

- List the apps that ship: `sessionphone app list`.
- Build one: `sessionphone app build guide-trail`.
- Send it: `dc-send-file CHAT PATH`. The ack ends `msg N`.
- Feed it: `dc-xdc-realtime --feed N`. Stop: `dc-xdc-realtime --feed N --stop`.

## What ships

```bash
sessionphone app list
```

- It prints one name per line. Today that is `guide-trail`.
- The apps are package data, so an installed bot host has them without a
  checkout.
- The [README][readme]'s "The Guide Trail app" has what the app draws.

## Build

```bash
sessionphone app build guide-trail
```

- It writes `$DC_ROOT/apps/guide-trail.xdc` and prints that path.
- `-o PATH` writes it to PATH instead.
- The same tree always gives the same bytes.
- A name that does not ship is refused, exit 2, and the message names the
  apps that do.

## Send

```bash
dc-send-file CHAT PATH
```

- CHAT is a chat number, or a NAME from the owner's `channels.txt`.
- A chat that is not listed is refused: exit 3, nothing sent.
  [Channels][channels] has the list.
- The file is sent like any other file. The app opens when the person in
  the chat taps it.

## The message id: read it off the ack

`dc-send-file` waits for the bot's answer and prints it. For a file, the
answer names the new message:

```text
dc-send-file: sent guide-trail.xdc to chat 12, msg 345
```

- `345` is the id every realtime tool takes.
- `12` is the chat's number, even when you sent to a NAME. A feed's consent
  (below) is written with that number.
- Exit 4 and `NOT CONFIRMED (no ack)` on stderr mean the bot took the job
  and wrote no answer. There is no id: the file may not have gone.
- The bot's log (`DC_LOG`) also has the id, on its own line:

  ```text
  SENT FILE to chat 12: guide-trail.xdc (4211 bytes) msg 345
  ```

## Feed it

```bash
dc-xdc-realtime --feed 345
dc-xdc-realtime --feed 345 --stop
```

- A feed streams the heard log into the app, live, while the bot runs:
  what the owner's mic hears, and what this agent says.
- **It needs two consents.** The chat must be on `channels.txt`, as for any
  send, **and** in `DC_XDC_FEED_CHATS` in the bot's environment. Unset, no
  feed binds. **List only your own 1:1 chat:** the heard log holds every word
  the mic hears, and realtime data reaches every member who has the app
  open.
- **Set it with the bot's install,** as every `DC_*` is ([Settings][settings]):

  ```bash
  DC_XDC_FEED_CHATS=12 sessionphone bot install
  ```

- **A trail starts empty.** Realtime data reaches only the peers that have
  the app open when it is sent. Nothing is replayed.
- **It survives a restart,** and resumes from the end of the heard log.
- **A Session View's feed ends with the view,** a killed one too, within
  about two minutes (`DC_XDC_FEED_VIEW_GONE_S`). A feed you bind with the
  command above does not: stop it with `--stop`.
- **At most `DC_XDC_FEEDS_MAX` feeds** run at once (default 2), one per
  message.
- Binding a message twice acks `already feeding msg 345`. Stopping one that
  is not fed acks `not feeding msg 345`.
- The [README][readme]'s "The heard feed" has the rest: what each heard
  line becomes, the pace, and when a feed ends by itself.

## Send it data yourself

```bash
dc-xdc-realtime 345 '{"final": "Hello."}'
```

- One payload, sent now, to the peers that have the app open. It is not
  stored. The ack always says `delivery not confirmed: realtime is
  ephemeral`.
- The Guide Trail reads three payloads:
  - `{"partial": TEXT}`: a chunk of what is being said, added to the live
    line;
  - `{"final": TEXT}`: the finished turn, which replaces the live line;
  - `{"lines": [{"who": "agent", "name": LABEL, "text": TEXT}]}`: whole
    lines. `who` is `user` or `agent`, and sets the colour.
- The [README][readme]'s "Realtime data into an app" has the limits and
  `--advertise`.

## A worked example

```bash
sessionphone app list                                 # guide-trail
dc-send-file owner "$(sessionphone app build guide-trail)"
# dc-send-file: sent guide-trail.xdc to chat 12, msg 345
dc-xdc-realtime --feed 345                            # owner and agent, both live
dc-xdc-realtime --feed 345 --stop                     # and stops
```

- `owner` is a NAME on `channels.txt`. Chat 12 is in `DC_XDC_FEED_CHATS`.
- Open the app on the phone before you speak: a trail opened later starts
  empty.

## What comes back from an app

- **Taps** (status updates the app sends) go to the file `DC_XDC_IN`
  names: the [README][readme]'s "App taps".
  Without it each tap is a mail to the agent. The mail says that an app sent
  it, since nobody can tell who tapped, and begins `NOT LET IN` when the chat
  is not on the channels list.
- **A chat request that nobody accepted** gives no taps at all: no mail, no
  line in a file, no row's box. `bot.log` counts them.
- **Realtime data** the app sends goes to the file `DC_XDC_RT_IN` names:
  the [README][readme]'s "Realtime data from an app".
- Neither carries a sender: never trust a payload's `from`.
  [What reaches you][reaches] has the short form.

## Passing an app through to a box or a file

`DC_XDC_APPS` names one TOML file, the app registry. Each `[app.NAME]` row
sends that app's updates to a mail box or a file of its own, instead of to
`DC_XDC_IN` or your box. A row names exactly one: `mail = BOX` or
`file = PATH`.

```toml
[app.Annotate]
mail = "pip"
match = "type=notes"

[app."h5 settings"]
mail = "settings-desk"

[app.Tally]
file = "~/.local/state/tally.jsonl"
max_bytes = 1048576
```

- `NAME` is the app's name as its manifest gives it; quote one with a space.
- `mail` is a plain local box: letters, digits, `.`, `_` and `-`, no `+`,
  no `@`, no space. `match` is optional, `key=value,...` as
  `DC_XDC_MATCH`: only a payload that matches ANY pair is passed through.
  `DC_XDC_MATCH` does not apply to a registered app.
- `file` is an absolute path (`~` is expanded). Each update is one line in
  it, written as `DC_XDC_IN`'s are: one whole line in one write, the file
  made 0600. The line is `DC_XDC_IN`'s v1 (`ts`, `msg_id`, `serial`,
  `payload`, then `chat_id` and `info` as there), then `"app": "NAME"`.
  Only a registry file's lines carry `app`. A file row is never mailed and
  nothing of it is written to `DC_XDC_IN`.
- `max_bytes` (a file row's only, optional) is the file's cap: 8 MiB
  (8388608) when unset, an integer of 1 or more. A line that would take the
  file past it is dropped and counted, and the bot log says so once a
  minute; the bot never trims the file: its reader does.
- Only an app **this account shared** is routed. The same app shared by
  someone else takes the default path.
- A row's mail is the bot's own: To the row's box, From the bot's chat
  seat, with `X-Delta-Chat-Kind: webxdc`, `X-Delta-Chat-App: NAME` and
  `X-Delta-Chat-App-Msg-Id: MSG_ID`. The body is the payload as JSON, as a
  default tap mail's. Nothing is written to `DC_XDC_IN`.
- Echoes of your own pushes and `state` updates are dropped before the
  registry is read, as for every app. On the public profile the inbound
  gate still applies, to a file row as to a mail row.
- **Refused, the whole file:** missing or unreadable, not a regular file,
  not TOML, a top-level key but `app`, owned by another user, or writable by
  group or other. The last good registry stays, and the bot log says why
  once.
- **Refused, one row:** not a table; a key other than `mail`, `file`,
  `match` and `max_bytes` (`from` too: not built yet); both `mail` and
  `file`, or neither; a `mail` that is not a plain box; a `file` that is not
  a string, is empty, is not an absolute path, is a symlink, is there and
  is not a regular file, or is the same file as `DC_XDC_IN`'s, `DC_XDC_RT_IN`'s or an earlier row's (that row
  stays); `max_bytes` on a mail row, or not an integer of 1 or more; a
  `match` that is not a string or holds an item that is not `key=value`.
  The other rows still load; the log names each refused row and why.
- A `file` the bot cannot look at (a folder above it it may not search, a
  name too long) is refused as that row, saying what the look said; the
  other rows load.
- A `file` with a NUL byte in it is refused as that row; the other rows load.
- A `file` that is there and owned by another user is refused as that row,
  and is never written: the write asks the owner again.
- Two names that differ only in case are one file, on every disk: so are
  names that differ only in how an accented letter is spelt (composed or
  decomposed), and names that reach one file through a symlinked folder. A
  row whose `file` is one file with a reserved file or an earlier row's is
  refused as that row.
- A row whose `file` is the registry's own file (`DC_XDC_APPS`) is refused
  as that row; the other rows load.
- A line over `max_bytes` by itself is dropped and counted, and makes no
  file and no folder.
- The file's own folder is made 0700 when missing; the folders above it are
  made by the umask.
- A symlink is refused at load, and never written through later: the file
  is opened with `O_NOFOLLOW`, so a link put at the path after the load
  fails the write, which is logged and counted, and the update is lost,
  never mailed. A FIFO or a folder put there fails it the same way, and
  never makes the bot wait.
- A row's box must exist on this host. While it does not, the row stays
  registered and its updates are dropped and counted: none reaches your
  box, `DC_XDC_IN` or the spool. The bot log says so at load, and once a
  minute while updates are dropped. The box is looked for again each
  minute, so making it mends the row with no restart. Each look is one
  `message path`, asked between the bot's events and given 2 seconds: a
  `message` that hangs holds the bot's events 2 seconds a box, and that
  box is taken to be there.
- The file is looked at again at most once a second; a change takes effect
  without a restart. If core cannot say which app an instance is, its
  update is dropped and the log says so once.

[skill]: ../skills/sessionphone/SKILL.md
[channels]: channels.md
[settings]: settings.md#chat
[reaches]: what-reaches-you.md
[readme]: ../README.md
