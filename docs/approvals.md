# A signed yes in a chat

An agent can send a request as a signed mail, a file in the chat. The
VoiceMode app draws it as a card. The person reads it and signs it with Face
ID, and the app sends an `approval` file back. sessionphone checks that file
and says in the chat whether it counts. **It starts nothing.**

1. Set `DC_APPROVAL_CHECK` to the program that judges, for the bot:

   ```bash
   DC_APPROVAL_CHECK=kitauth sessionphone bot install
   ```

2. Send the request: `dc-send-file CHAT request.eml`. The bot keeps a copy.
3. When the answer comes, the bot runs `PROGRAM approval REQUEST ANSWER`
   with two paths: its own copy of the request, and the answer.

The program is looked for beside the bot's own `message` first, then on its
PATH. It prints one line and exits to match:

- `yes: WHY`, exit 0: it counts.
- `no: WHY`, exit 1: it does not.
- `unchecked: WHY`, exit 2: it could not look.
- Anything else, or no answer in 20 seconds: not checked. That is never a yes.

The chat gets the answer as a reply, and the mail to the agent carries it as
`X-Delta-Chat-Approval: yes: WHY`.

An approval counts only when it comes encrypted, in a chat of two, and in the
chat the request was sent to. The copy of a request is readable by you alone,
and goes when the next request is sent after its 30 days.

## The phone's key

An approval counts only when the phone's key is on the person's signed list.
The app sends its key as a message, one line, before the first approval. The
bot runs `PROGRAM key FILE` on it, and the answer has the same three forms:

- `yes`: the bot puts a tick (✅) on the key's message, and the app then lets
  the person approve.
- `no`: the bot answers once, in the program's own words, and asks again: each
  minute for an hour, then every ten minutes for a week.
- `unchecked`: nothing is said, and the bot asks again.

It asks at once when the key is sent again and when a request goes to that
chat. After an approval that did not count it asks about the ticked keys again,
and takes the tick off one that is no longer on the list. `dc-react` refuses a
message that holds a key, because a second reaction would replace the tick.

In a chat the bot has sent no request to, a key is kept and nothing is run or
said. The bot never writes the list, and the tick is a hint for the screen: an
approval is judged by itself.
