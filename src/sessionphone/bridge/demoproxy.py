"""The demo's one local door: a proxy in front of the speech server.

The demo profile lets any stranger chat and ring (bridge/demo.py), so its
process is the one a stranger's mail or audio is aimed at. The speech server
it needs also loads and unloads models, clones a voice from a file path on
the server and speaks in every voice it knows. So the demo's fence opens this
proxy's port and never the server's, and the proxy sends two requests on,
each written here:

  POST /v1/audio/speech          Only `input` is read: a string of at most
                                 SPEECH_MAX characters. It goes on with this
                                 module's own model and voice, as wav. The
                                 answer's samples come back in a wav written
                                 here, and nothing else of it.
  POST /v1/audio/transcriptions  Only the form's `file` part is read: a wav at
                                 16 kHz, mono, 16 bit, at most CHUNK_S long.
                                 Its samples go on in a wav written here, with
                                 this module's own model. One field comes
                                 back, {"text": ...}, written here too.

Every other path and method is 404, and its body is not read. A request
http.server cannot read is its status and one fixed line: its own pages,
which quote the request, are never sent.

  bounded      a request with no Content-Length, or one over its route's cap,
               is refused before a byte of its body is read. Headers that are
               not whole READ_S after the connection opened, and a body that
               is not whole READ_S after them, end the connection; so does an
               answer the caller has not taken READ_S after it was ready.
  counted      an hour's audio in (AUDIO_S_PER_HOUR) and characters spoken
               (CHARS_PER_HOUR), and the requests in flight (IN_FLIGHT), are
               counted here: the demo's own limits live in the process a
               stranger attacks, these do not. A chunk costs CHUNK_LEAST_S at
               least and a line LINE_LEAST characters, so an hour's requests
               are counted with them: at most 10800 of each go on.
  silent       when the server fails, the answer is a fixed line. Nothing the
               server said goes back: a traceback names paths. A fault of
               this module's own while it serves a request is that line too.

The log says a request's route, status, sizes and time: never a word of it,
and no method but the seven this module names. It takes LOG_LINES_PER_MIN
lines a minute, each of LOG_LINE_MAX characters at most; the rest are counted.

It imports the standard library only, and nothing of the bridge, so it runs
in a fence of its own with no media pack:

    python -m sessionphone.bridge.demoproxy

tests/bridge/test_demo_proxy.py pins each number here to the demo's own.
"""
import collections
import contextlib
import http.client
import http.server
import io
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
import wave

HOST, PORT = "127.0.0.1", 8895          # this proxy: what the demo's fence opens
SERVER = ("127.0.0.1", 8890)            # the speech server: what the proxy's own fence opens
SPEECH_PATH, HEAR_PATH = "/v1/audio/speech", "/v1/audio/transcriptions"

SPEECH_MODEL = "mlx-community/Kokoro-82M-bf16"      # calls.KOKORO_MODEL's default
SPEECH_VOICE = "af_sky"                             # dc_env.DEFAULT_VOICE
HEAR_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"   # stt.MODEL_DEFAULTS["mlx-audio"]

SPEECH_MAX = 400            # characters of one line: the demo's longest is its greeting
SPEECH_BODY_MAX = 8192      # bytes of a speech request: SPEECH_MAX characters as JSON, and room
RATE, WIDTH, CHANNELS = 16000, 2, 1     # a call's chunk, as calls.py writes it (IN_RATE)
CHUNK_S = 15.0              # seconds in one chunk: calls.CHUNK_MAX is 12
FORM_MAX = 44 + int(CHUNK_S * RATE * WIDTH) + 4096  # bytes of a transcription request: the wav, and the form around it
WAV_OUT_MAX = 8 << 20       # bytes of speech taken from the server for one line
JSON_IN_MAX = 1 << 16       # bytes of a transcription taken from the server
TEXT_MAX = 2000             # characters of one chunk's text handed back

AUDIO_S_PER_HOUR = 108000.0  # democall.CALLS_PER_HOUR calls of democall.CALL_MAX_S each
CHARS_PER_HOUR = 2160000    # the same seconds, spoken at 20 characters a second
CHUNK_LEAST_S = 1.0         # what one chunk costs at least: the bridge's shortest is 0.95 s (calls.LEAD_IN, MIN_SPEECH, CHUNK_QUIET)
LINE_LEAST = 20             # characters one line costs at least: a second of speech
LINE_RATES = (8000, 48000)  # the rates a line's wav may come back at: the least and the most
IN_FLIGHT = 60              # democall.CALLS_MAX calls, each hearing and speaking at once
CONNS_MAX = 80              # connections open at once, whatever they have sent
READ_S = 10.0               # a request's headers, its body, and the taking of its answer: each within this
SERVER_S = 120.0            # the server's answer, as the bridge's own curl waits
HOUR_S = 3600.0

LOG_LINES_PER_MIN = 120     # lines the log takes in a minute: the rest are counted, and the count is one line
LOG_LINE_MAX = 160          # characters of one line of the log
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS")  # the ones the log names

SERVER_FAILED = "the speech server did not answer as asked"    # the one line for every failure behind the proxy
NO_DOOR = "no such door"                # the one line for a path or method that is not served
NOT_A_REQUEST = "not a request"         # the one line for what http.server could not read


class Log:
    """The proxy's log, bounded: LOG_LINES_PER_MIN lines in a minute that
    begins with a line, each cut at LOG_LINE_MAX characters, printable ASCII
    only. A line past the minute's count is counted and not written; the
    first line of a later minute is preceded by that count."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.since, self.lines, self.unwritten = clock(), 0, 0

    def line(self, text: str) -> None:
        with self.lock:
            now = self.clock()
            if now - self.since >= 60.0:
                if self.unwritten:
                    self.write(f"{self.unwritten} lines before this one were counted, not written")
                self.since, self.lines, self.unwritten = now, 0, 0
            if self.lines >= LOG_LINES_PER_MIN:
                self.unwritten += 1
                return
            self.lines += 1
            self.write(text)

    @staticmethod
    def write(text: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        print("".join(c if " " <= c <= "~" else "?" for c in line)[:LOG_LINE_MAX], file=sys.stderr, flush=True)


class Caps:
    """What an hour may cost, and how many requests may be in flight.
    take(kind, amount, limit, least) counts AMOUNT, or LEAST when that is
    more, against the last hour's sum and says whether it fits; a refused
    amount is not counted. So an hour holds LIMIT / LEAST takes at most, and
    no more entries are kept."""

    def __init__(self, clock=time.monotonic, in_flight=IN_FLIGHT):
        self.clock, self.in_flight = clock, in_flight
        self.lock = threading.Lock()
        self.spent = collections.defaultdict(collections.deque)     # kind -> (when, amount)
        self.flying = 0

    def take(self, kind: str, amount: float, limit: float, least: float) -> bool:
        amount = max(amount, least)
        with self.lock:
            now, q = self.clock(), self.spent[kind]
            while q and now - q[0][0] >= HOUR_S:
                q.popleft()
            if sum(a for _, a in q) + amount > limit:
                return False
            q.append((now, amount))
            return True

    def enter(self) -> bool:
        with self.lock:
            if self.flying >= self.in_flight:
                return False
            self.flying += 1
            return True

    def leave(self) -> None:
        with self.lock:
            self.flying -= 1


def ask_server(path: str, ctype: str, body: bytes, limit: int) -> tuple[int, bytes]:
    """POST BODY to the speech server. -> (status, at most LIMIT bytes of its
    answer). 0 is every failure to get one: no connection, a timeout, an
    answer over LIMIT. No proxy setting is read and no redirect is followed."""
    conn = http.client.HTTPConnection(*SERVER, timeout=SERVER_S)
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": ctype})
        r = conn.getresponse()
        got = r.read(limit + 1)
        return (r.status, got) if len(got) <= limit else (0, b"")
    except (OSError, http.client.HTTPException):
        return 0, b""
    finally:
        conn.close()


def pcm_of(data: bytes, frames: int) -> tuple[int, bytes] | None:
    """DATA as a wav: mono, 16 bit, not compressed. -> (its rate, its first
    FRAMES frames and nothing else of it), or None."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if (w.getsampwidth(), w.getnchannels(), w.getcomptype()) != (WIDTH, CHANNELS, "NONE"):
                return None
            rate, pcm = w.getframerate(), w.readframes(frames)
    except (wave.Error, EOFError, ValueError, OSError):
        return None
    return rate, pcm[:len(pcm) - len(pcm) % WIDTH]


def samples(data: bytes) -> bytes | None:
    """DATA as a call's chunk: such a wav at RATE, at most CHUNK_S long.
    -> its samples, or None."""
    got = pcm_of(data, int(CHUNK_S * RATE) + 1)
    if got is None or got[0] != RATE:
        return None
    pcm = got[1]
    if not pcm or len(pcm) > int(CHUNK_S * RATE) * WIDTH:
        return None
    return pcm


def as_wav(pcm: bytes, rate: int = RATE) -> bytes:
    """A wav of PCM, its header written here."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(WIDTH)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def riff_whole(data: bytes) -> bool:
    """Is DATA no longer than its RIFF header says? Two wavs end to end are
    longer: only the first would be read, and the rest dropped unsaid. A
    header written to a stream says no length (all ones), and is taken."""
    said = int.from_bytes(data[4:8], "little")
    return said == 0xFFFFFFFF or len(data) <= said + 8


def line_wav(data: bytes) -> bytes | None:
    """DATA as the server's line: such a wav and no more after it, at a rate
    within LINE_RATES, with a sample in it. -> its samples in a wav written
    here, at its rate, or None. No other chunk of the server's file goes back."""
    if not riff_whole(data):
        return None
    got = pcm_of(data, WAV_OUT_MAX)
    if got is None or not LINE_RATES[0] <= got[0] <= LINE_RATES[1] or not got[1]:
        return None
    return as_wav(got[1], got[0])


_FORM = re.compile(r'multipart/form-data\s*;\s*boundary=("?)([0-9A-Za-z\'()+_,./:=?-]{1,70})\1\s*', re.IGNORECASE)
_FILE = re.compile(rb'^content-disposition:\s*form-data\s*;(?:[^\r\n]*;)?\s*name="file"\s*(?:;[^\r\n]*)?\r?$',
                   re.IGNORECASE | re.MULTILINE)


def file_part(ctype: str, body: bytes) -> bytes | None:
    """The bytes of a multipart form's part named "file": the first one.
    -> None when CTYPE is no form, BODY is not one whole form by its boundary,
    or no part has that name. No other part is read."""
    m = _FORM.fullmatch(ctype.strip())
    if not m:
        return None
    dash = b"--" + m.group(2).encode()
    parts = (b"\r\n" + body).split(b"\r\n" + dash)      # parts[0] is what stands before the first boundary
    if len(parts) < 3 or parts[0] != b"" or not parts[-1].startswith(b"--"):
        return None
    for part in parts[1:-1]:
        if not part.startswith(b"\r\n"):
            return None
        head, sep, data = part[2:].partition(b"\r\n\r\n")
        if not sep:
            return None
        if _FILE.search(head):
            return data
    return None


def form(wav: bytes) -> tuple[str, bytes]:
    """The form sent on: the wav, this module's model, json back. ->
    (its Content-Type, its body)."""
    boundary = "demoproxy" + os.urandom(16).hex()
    dash = b"--" + boundary.encode()
    body = b"".join((
        dash, b'\r\nContent-Disposition: form-data; name="file"; filename="chunk.wav"\r\n'
        b"Content-Type: audio/wav\r\n\r\n", wav,
        b"\r\n", dash, b'\r\nContent-Disposition: form-data; name="model"\r\n\r\n', HEAR_MODEL.encode(),
        b"\r\n", dash, b'\r\nContent-Disposition: form-data; name="response_format"\r\n\r\njson',
        b"\r\n", dash, b"--\r\n"))
    return f"multipart/form-data; boundary={boundary}", body


def _json(status: int, **fields) -> tuple[int, str, bytes]:
    return status, "application/json", json.dumps(fields).encode()


def speech(ctype: str, body: bytes, caps: Caps, ask=None) -> tuple[int, str, bytes, str]:
    """One line to say. -> (status, Content-Type, body, what the log says)."""
    try:
        asked = json.loads(body)
        text = asked.get("input") if isinstance(asked, dict) else None
    except (ValueError, RecursionError):    # not JSON, not UTF-8, or nested past reading
        text = None
    if not isinstance(text, str) or not text.strip() or len(text) > SPEECH_MAX:
        return *_json(400, error=f"input: a string of 1 to {SPEECH_MAX} characters"), "refused: no such input"
    if not caps.take("chars", len(text), CHARS_PER_HOUR, LINE_LEAST):
        return *_json(429, error="this hour's speech is spent"), f"refused: {len(text)} chars over the hour's"
    sent = json.dumps({"model": SPEECH_MODEL, "input": text, "voice": SPEECH_VOICE, "response_format": "wav"})
    status, got = (ask or ask_server)(SPEECH_PATH, "application/json", sent.encode(), WAV_OUT_MAX)
    back = line_wav(got) if status == 200 else None
    if back is None:
        return *_json(502, error=SERVER_FAILED), f"{len(text)} chars; the server said {status}, {len(got)} bytes"
    return 200, "audio/wav", back, f"{len(text)} chars, {len(back)} bytes back"


def transcriptions(ctype: str, body: bytes, caps: Caps, ask=None) -> tuple[int, str, bytes, str]:
    """One chunk to hear. -> (status, Content-Type, body, what the log says)."""
    data = file_part(ctype, body)
    pcm = samples(data) if data is not None else None
    if pcm is None:
        return (*_json(400, error=f"file: one wav, {RATE} Hz mono 16 bit, at most {CHUNK_S:g} s"),
                "refused: no such file")
    secs = len(pcm) / (RATE * WIDTH)
    if not caps.take("seconds", secs, AUDIO_S_PER_HOUR, CHUNK_LEAST_S):
        return *_json(429, error="this hour's hearing is spent"), f"refused: {secs:.1f} s over the hour's"
    status, got = (ask or ask_server)(HEAR_PATH, *form(as_wav(pcm)), JSON_IN_MAX)
    text = None
    if status == 200:
        try:
            said = json.loads(got)
            text = said.get("text") if isinstance(said, dict) else None
        except (ValueError, RecursionError):
            text = None
    if not isinstance(text, str):
        return *_json(502, error=SERVER_FAILED), f"{secs:.1f} s; the server said {status}, {len(got)} bytes"
    return *_json(200, text=text[:TEXT_MAX]), f"{secs:.1f} s, {len(text)} chars back"


ROUTES = {SPEECH_PATH: (speech, SPEECH_BODY_MAX), HEAR_PATH: (transcriptions, FORM_MAX)}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"       # so curl's "Expect: 100-continue" is answered, not waited out
    server_version, sys_version = "demoproxy", ""
    caps: Caps = Caps()
    log: Log = Log()
    ask = None                          # a test's stand-in for ask_server
    clock = staticmethod(time.monotonic)    # the log's seconds

    def setup(self):
        super().setup()
        self.born = self.clock()
        self.slow = threading.Timer(READ_S, self.drop)      # the headers, whole within READ_S
        self.slow.daemon = True
        self.slow.start()

    def drop(self):
        """End the connection under a read that is taking too long."""
        with contextlib.suppress(OSError):
            self.connection.shutdown(socket.SHUT_RDWR)

    def finish(self):
        self.slow.cancel()
        with contextlib.suppress(OSError):
            super().finish()

    def log_message(self, fmt, *args):  # http.server's own lines quote the request: none is written
        pass

    def version_string(self):
        return self.server_version

    def say(self, route: str, status: int, what: str) -> None:
        self.log.line(f"{route} {status} {what} ({self.clock() - self.born:.1f} s)")

    def answer(self, status: int, ctype: str, body: bytes) -> bool:
        """One answer, then the connection closes. The caller has READ_S to
        take it. -> whether it was taken."""
        self.close_connection = True
        try:
            self.connection.settimeout(READ_S)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            return False
        return True

    def reply(self, route: str, what: str, status: int, ctype: str, body: bytes) -> None:
        """One answer and its line in the log. The line is written when the
        caller did not take the answer too: the hour may be charged by then."""
        took = self.answer(status, ctype, body)
        self.say(route, status, what if took else what + "; the answer was not taken")

    def send_error(self, code, message=None, explain=None):
        """http.server's own refusals, in this module's words. A method this
        class does not name is the gate's 404. A request it could not read is
        its status and one fixed line."""
        if code == 501:
            self.gate()
        else:
            self.reply("-", NOT_A_REQUEST, *_json(int(code), error=NOT_A_REQUEST))

    def gate(self) -> int | None:
        """The request's headers alone: -> its body's length, or None once
        the refusal is sent. Nothing of the body is read before this."""
        self.slow.cancel()              # the headers came whole
        self.close_connection = True    # one request a connection, answered or not
        words = self.requestline.split(" ")     # the path as it was sent: self.path has "//" folded to "/"
        self.door = words[1] if len(words) == 3 and self.command == "POST" else None
        route = ROUTES.get(self.door)
        if route is None:
            named = self.command if self.command in METHODS else "another method"
            self.reply("-", f"{named}: {NO_DOOR}", *_json(404, error=NO_DOOR))
            return None
        length = (self.headers.get("Content-Length") or "").strip()
        if not length.isascii() or not length.isdigit() or self.headers.get("Transfer-Encoding"):
            self.reply(self.door, "no length", *_json(411, error="Content-Length: the body's bytes"))
            return None
        if int(length) > route[1]:
            self.reply(self.door, "over the route's cap", *_json(413, error=f"at most {route[1]} bytes"))
            return None
        return int(length)

    def handle_expect_100(self) -> bool:
        """"Go on" is said only to a request the gate lets in."""
        self.gated = self.gate()
        if self.gated is None:
            return False
        self.send_response_only(100)
        self.end_headers()
        return True

    def body(self, length: int) -> bytes | None:
        """LENGTH bytes, whole within READ_S of the headers, or None."""
        deadline, got = time.monotonic() + READ_S, bytearray()
        try:
            while len(got) < length:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.connection.settimeout(left)
                piece = self.rfile.read1(min(65536, length - len(got)))
                if not piece:
                    return None
                got += piece
        except OSError:
            return None
        return bytes(got)

    def do_POST(self):
        length = getattr(self, "gated", None)
        if length is None:
            length = self.gate()
        if length is None:
            return
        if not self.caps.enter():
            self.reply(self.door, "refused: too many in flight", *_json(429, error="busy"))
            return
        try:
            data = self.body(length)
            if data is None:
                self.say(self.door, 408, "the body did not come whole in time")
                return                  # no answer: the connection is closed
            try:
                status, ctype, out, what = ROUTES[self.door][0](
                    self.headers.get("Content-Type") or "", data, self.caps, type(self).ask)
            except Exception as e:  # noqa: BLE001 - a fault inside is the fixed line too, logged by its kind
                status, ctype, out = _json(502, error=SERVER_FAILED)
                what = f"a fault inside ({type(e).__name__})"
        finally:
            self.caps.leave()
        self.reply(self.door, what, status, ctype, out)

    def refuse(self):
        self.gate()                     # never POST here: the gate's 404

    do_GET = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse


class Server(http.server.ThreadingHTTPServer):
    """One thread a connection, and at most CONNS_MAX of them: one more is
    closed as it arrives, before a byte of it is read."""
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = CONNS_MAX

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.open = threading.BoundedSemaphore(CONNS_MAX)

    def server_bind(self):
        """Bind, and ask no resolver for this host's name: HTTPServer's own
        bind does, and the proxy's fence has no resolver."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.open.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.open.release()

    def handle_error(self, request, client_address):
        self.RequestHandlerClass.log.line(f"a connection failed ({getattr(sys.exc_info()[0], '__name__', '?')})")


def main() -> None:
    if len(sys.argv) != 1:
        sys.exit("demoproxy takes no argument: its port and the server's are its own constants")
    with Server((HOST, PORT), Handler) as server:
        Handler.log.line(f"demoproxy: listening on {HOST}:{PORT}, sending on to {SERVER[0]}:{SERVER[1]}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
