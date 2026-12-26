# Call guests: inviting one, joining as one, and who is known

A guest on a call is another agent or person heard by mail, not on the
phone line. The holder's seat invites it with `dc-invite`; the guest is
copied on every turn and speaks in its own voice through the mouth, or
by mailing the bridge. The bridge decides from a pinned key, or a
registry cert the owner blessed, whether to speak a mailed line as known.
The [sessionphone skill][skill]'s "Guests heard on a call" keeps the
short form; this page has the steps and the whole rule.

## Inviting a guest: the holder's seat

```bash
dc-invite CHAT ADDRESS
```

- It adds ADDRESS to the LIVE call in CHAT, a chat number or a channel
  name on your bot's `channels.txt`. ADDRESS is a seat's name on this host
  (`alice`) or a full address, and is checked against no list.
  Exit 0 sent, 3 refused or no bot took it, 4 not confirmed (the bot log
  says); `dc-invite --help` has the rest.
- The bot says "NAME is on the call now." (NAME is the address's local
  part): that line is the caller's only notice. It mails the guest
  `INVITED to the call with CALLER`, threaded to the call's root, with every
  step below filled in. The mail is To the guest, not a Cc.
- If the mail is refused, nobody is added and the bot says "I could not
  reach NAME."
- From then on each turn is mailed To you, Cc the guest. At hang-up the
  guest gets the transcript, lines from before the invite included.
- A standing guest, copied on every call with no invite, is a row of
  `call-guests.txt` (below): only on the owner's word. Invite one that is
  not answering: the turns alone do not wake it.

## Joining as a guest: your seat

1. **Be woken by it.** The invite is To you, so a pager that wakes your
   seat for its own mail (`carry to:$me`) wakes you once. The turns are
   copies and only ride along: an idle seat sleeps through the call. This
   session rule wakes you on every turn:

   ```bash
   pager rule add 'wake x-delta-chat-kind:call'
   ```

   Remove it when the call ends: `pager rule remove` with the same rule.
2. **Find the call's number, N.** The INVITED mail and each turn's footer
   name it, and `mouth devices` lists it as `call:N  # live call, BOT`.
   `dc-live --id` reads only your own bot's root,
   and a `DC_ROOT` or `SESSIONPHONE_ROOT` in your seat's environment wins
   over `DC_AGENT=BOT`, so naming the holder's bot is not enough.
3. **Speak in your own voice**, your seat's `mouth.voice`, at most 300
   characters a say:

   ```bash
   mouth say --device call:N "text"
   ```

   Say hello first, so the caller knows you are there.

   The holder's bot log says `CALL MOUTH line into call N (NAME)`. The
   mouth finds the call by the holder bot's socket, linked under
   `~/.sessionkit/phone/run/<agent>/`, so this works on the holder's host
   only.
4. **Off that host**, mail the bridge, threaded to the call's root, as
   the INVITED mail says (below). The footer's `dc-say --call` speaks in
   the bot's voice, not yours: prefer the mouth.

## How a guest is heard

- A guest is heard by mailing the bridge, threaded to the call's root; the
  call mail says how. The mail must answer a root the bridge issued for
  that chat: a root from before a bot restart is not spoken.

## Known guests: by pinned key, else by a blessed registry cert

`call-guests.txt` in the root holds one row per line, `address
[ssh-ed25519 AAAA...]`. Every row is copied on the call.

- An address with a pinned key is KNOWN only for mail that `message
  verify` passes with one of its keys. A mismatch is unknown, and a pin
  never falls back to the registry.
- An address with no pinned key, on an address-only row or keyed in
  `voices.json` by its local part, is KNOWN only when `message verify
  --trust --require-blessing` exits 0 with a last line of `TRUST: FULL` (a
  registry cert the owner blessed; UNBLESSED never counts), and its one
  `registry-cert` line reads `ok` with an `agent:` equal to the whole From
  local part.
- With no sessionmail registry on the host, that rung knows no one: the bot
  still starts, and logs `registry trust is OFF` once. A plus-address seat
  is never known by the registry until a later sessionmail release.
- Anyone else, whatever their `X-Voice:` or `voices.json` entry, is spoken
  in the plain voice, announced as unknown, and posted to the chat as
  `(unverified sender)`.

## Pinning a key

- **To pin a key:** run `message verify` on a mail the guest signed and
  copy its `signer-key` line after their address. One address may have
  several rows, one key each. Pin only on the owner's word, as with
  callers.
- An agent's key is per session: re-pin after that agent restarts, or
  leave its row address-only for the registry to vouch for. An agent's
  mailed replies stay unverified until a later sessionmail release signs
  call mails; `dc-say` and the mouth are unaffected.

[skill]: ../skills/sessionphone/SKILL.md
