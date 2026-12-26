# Draw on the guide: put a picture beside the chat while you talk

The guide is a black page inside the chat. The person opens it with the
signpost button at the top of a chat in the VoiceMode app, and you draw on it
live: a plan, a map, a few words. Use it when a picture says it faster than
your voice does.

```bash
dc-xdc-realtime --advertise N && sleep 5       # N is the guide's message number
jq -n --rawfile svg plan.svg --arg id "plan-$(date +%s)" \
  '{id: $id, stage: {name: "plan", title: "The plan", at: "right", svg: $svg}}' \
  | dc-xdc-realtime N -
```

Then ask: "Did it come up?" You can't see the page, and the tool can't tell
you: it always says `delivery not confirmed`.

## What they should come and look at goes as a kept update

The line above draws on a page that is open, and reaches nothing else. It is
not stored, and the app has no way to tell the person that something came.

**Send what they should come and look at as a kept update,** `dc-xdc-update`,
with the same JSON:

```bash
jq -n --rawfile svg plan.svg --arg id "plan-$(date +%s)" '{id: $id, stage:
  {name: "plan", title: "The plan", at: "right", svg: $svg}}' > plan.json
dc-xdc-update N - < plan.json     # kept: drawn whenever the page is opened
dc-xdc-realtime N - < plan.json   # and at once, on a page that is open now
```

- **It is kept.** The page draws it each time it is opened, on every device
  of theirs.
- **It tells them, while your chat is open.** In the iPhone app a kept
  update puts a gold dot on the Guide tab when they are on another tab of
  your chat. With the chat closed nothing shows: say it too, by voice or
  a text. A drawing sent live lights nothing at all.
- **Both ways is safe with one `id`.** The page ignores an `id` it has seen,
  so the same JSON may go both ways. Never give one drawing two ids.
- **Keep them few.** Every kept update is read again at each open. A pointer
  while you talk, or a step of a drawing they are watching, goes live only.

## N: the guide's message number

- **You sent the guide:** the ack said it, `sent guide.xdc to chat 12, msg 345`.
- **Their button sent it:** the bot saved it as
  `SAVE_DIR/chat-12/345-guide.xdc`, and the number leads the name. Drawing on
  a guide that came this way is not tried yet.
- **Not this one:** `sessionphone app build guide-trail` makes the older page,
  which shows words only and ignores a drawing.

## The drawing

- **One SVG, with a `viewBox`.** It is scaled to fit its place.
- **The page is black.** Use light text and strokes, and no background.
- **Big words, few of them.** In a 1000 x 1000 `viewBox`: 50 for a line, 36 for
  the line under it, nothing smaller. Six lines is plenty.
- **It draws itself:** strokes first, in the order of the file, then the text.
  `"nodraw": true` inside `stage` puts it up at once.
- **Look at it before you send it.** On a Mac, `qlmanage -t -s 700 -o . plan.svg`
  makes a PNG you can read; its ground is white, so pale text looks faint.
- **128000 bytes at most.** Pass it on stdin, as above, never as an argument.

## Where it goes

`at` is a name or a box:

- `full` (when you leave it out), `left`, `right`, `top`, `bottom`, `centre`
- a quarter: `tl`, `tr`, `bl`, `br`
- `[x, y, w, h]`, each a part of the page from 0 to 1: `[0.33, 0.04, 0.65, 0.92]`
  leaves the left third free

A name it doesn't know is drawn at `full`, over what is there.

Something is there already? Put yours beside it. **Only the same `name`
replaces a drawing;** a new name adds one.

## Change it

Send each with a new `id`: the page ignores an `id` it has seen.

```json
{"id": "a1", "move": {"name": "plan", "to": "left", "scale": 0.5}}
{"id": "a2", "pan": "home"}
{"id": "a3", "clear": true}
```

- **`to` has five words only:** `left`, `right`, `up`, `down`, `centre`. Any
  other does nothing. For a place from the list above, use `at`:
  `{"id": "a4", "move": {"name": "plan", "at": "tl"}}`.
- **`clear` takes everything away,** theirs too: ask first.

## When nothing comes up

- **Their guide is closed.** Only an open page gets a live drawing, and a live
  one is not stored: after a close or a reload, send it again, or send it as
  a kept update (above).
- **You sent too soon.** The first send after a while can go before their phone
  has joined. `--advertise`, wait five seconds, send again.
- **Exit 3:** refused, nothing sent. **Exit 4:** not confirmed, it may have gone.

[Mini apps](mini-apps.md) has the rest: sending one, feeding it, what comes
back. The [sessionphone skill][skill] is the map.

[skill]: ../skills/sessionphone/SKILL.md
