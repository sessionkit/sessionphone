"""The demo's speech proxy: two requests go on, each written by the proxy.

bridge/demoproxy.py stands between the demo profile and the speech server. The
demo's fence opens the proxy's port and never the server's. What is pinned:

  two doors    POST speech and POST transcriptions are served; every other
               path and method is 404, with the server never asked.
  written here speech sends on only `input`, with the proxy's model and voice:
               a caller's voice, model, ref_audio and the rest are dropped.
               transcriptions sends on only the file part's samples, in a wav
               the proxy wrote, with the proxy's model: every other part, and
               every byte of the file that is not a sample, is dropped.
  handed back  speech: the answer's samples, in a wav the proxy wrote.
               transcriptions: {"text": ...} and no other field of the
               server's. A failure behind the proxy is one fixed line:
               nothing the server said.
  bounded      no Content-Length, or one over the route's cap, is refused
               with the body unread, and "100 Continue" is never said to
               one; slow headers and a slow body end the connection.
  counted      an hour's characters and audio seconds, the requests in
               flight, the open connections; a chunk and a line each cost a
               least amount, so an hour's requests are counted too.
  the log      sizes and times, never a word of a request, no method but the
               seven it names; so many lines a minute, the rest counted; a
               line for an answer that was not taken.
  the demo's   each number equals the demo's own (democall, calls, stt), and
               the bridge's own curl lines are answered.

The speech server is a stand-in (Ask). The proxy itself runs for real on a
port of this machine's choosing: sockets on localhost, nothing beyond it.
"""
import email
import io
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
import wave

import pytest

from sessionphone.bridge import calls, dc_env, demo, democall, demoproxy, stt

P = demoproxy
SECRET = "/Users/m/.voicemode/voices/luke/default.wav"      # what a server's traceback would name


def pcm(n: int) -> bytes:
    return (bytes(range(256)) * (n // 256 + 1))[:n]


def wav(seconds=1.0, rate=16000, width=2, channels=1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(pcm(int(seconds * rate) * width * channels))
    return out.getvalue()


WAV = wav(1.0)
SPOKEN = wav(0.5, rate=24000)           # what the server says back: a wav of its own kind


def form(parts, boundary="curlBoundary7MA4YWxk") -> tuple[str, bytes]:
    """A form as curl writes one. PARTS: (name, filename or None, bytes)."""
    out = b""
    for name, filename, data in parts:
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'.encode()
        if filename:
            out += f'; filename="{filename}"\r\nContent-Type: audio/wav'.encode()
        out += b"\r\n\r\n" + data + b"\r\n"
    return f"multipart/form-data; boundary={boundary}", out + f"--{boundary}--\r\n".encode()


def unform(ctype: str, body: bytes) -> list[tuple[str, bytes]]:
    """A form's parts, read by the standard library and not by the proxy."""
    msg = email.message_from_bytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + body)
    assert msg.is_multipart()
    return [(p.get_param("name", header="content-disposition"), p.get_payload(decode=True)) for p in msg.get_payload()]


class Ask:
    """The speech server's stand-in: what it was asked, and one answer for all."""

    def __init__(self, status=200, body=SPOKEN):
        self.status, self.body, self.calls = status, body, []
        self.hold, self.inside = None, threading.Semaphore(0)

    def __call__(self, path, ctype, body, limit):
        self.calls.append((path, ctype, body, limit))
        if self.hold is not None:
            self.inside.release()
            self.hold.wait(10)
        return self.status, self.body


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def said(text="hello", **more) -> bytes:
    return json.dumps({"input": text, **more}).encode()


# ---- speech: only the line goes on

def test_speech_sends_on_only_the_line_with_the_proxys_own_model_and_voice():
    ask = Ask()
    body = said("open sesame", voice="luke", model="some/other-model", ref_audio=SECRET, ref_text="his words",
                instruct="shout", response_format="mp3", stream=True, lang_code="de")
    status, ctype, out, what = P.speech("application/json", body, P.Caps(), ask)
    assert (status, ctype, out) == (200, "audio/wav", SPOKEN)
    (path, sent_type, sent, limit), = ask.calls
    assert (path, sent_type, limit) == ("/v1/audio/speech", "application/json", P.WAV_OUT_MAX)
    assert json.loads(sent) == {"model": P.SPEECH_MODEL, "input": "open sesame", "voice": P.SPEECH_VOICE,
                                "response_format": "wav"}
    assert "sesame" not in what, "the log's line holds no word of a request"


@pytest.mark.parametrize("body", [
    b"", b"not json", b"[]", b'"hello"', b'{"input": 5}', b'{"input": ""}', b'{"input": "   "}',
    b'{"text": "hello"}', b'{"input": null}', b'{"input": ["hello"]}', b"\xff\xfe\xfd", b"[" * 6000,
    said("x" * (P.SPEECH_MAX + 1)),
])
def test_speech_refuses_what_is_not_one_line_and_asks_the_server_nothing(body):
    ask, caps = Ask(), P.Caps()
    status, ctype, out, what = P.speech("application/json", body, caps, ask)
    assert status == 400 and ask.calls == [] and not caps.spent["chars"]
    assert "input" in json.loads(out)["error"]


def chunked(clean: bytes, extra: bytes, before=True) -> bytes:
    """CLEAN, a wav, with one more chunk in it: before its samples or after."""
    riff = bytearray(clean)
    at = riff.index(b"data") if before else len(riff)
    riff[at:at] = extra
    riff[4:8] = (len(riff) - 8).to_bytes(4, "little")
    return bytes(riff)


LIST = b"LIST" + (4 + 8 + len(SECRET) + 1).to_bytes(4, "little") + b"INFOISFT" + \
    (len(SECRET) + 1).to_bytes(4, "little") + SECRET.encode() + b"\x00"


@pytest.mark.parametrize("before", [True, False])
def test_speech_hands_back_the_samples_under_a_header_of_its_own(before):
    dirty = chunked(SPOKEN, LIST, before)
    assert SECRET.encode() in dirty and len(LIST) % 2 == 0
    status, ctype, out, what = P.speech("application/json", said(), P.Caps(), Ask(200, dirty))
    assert (status, ctype) == (200, "audio/wav")
    assert out == SPOKEN == P.as_wav(pcm(24000), 24000), "the samples, at the server's rate, and no other chunk"
    assert b"Users" not in out and b"LIST" not in out and f"{len(SPOKEN)} bytes back" in what


def test_two_wavs_end_to_end_are_not_handed_back_as_the_first():
    """2400 frames of 7200 came back, with a 200."""
    for more in (SPOKEN, SPOKEN + SPOKEN, b"x"):
        ask = Ask(200, SPOKEN + more)
        status, _, out, what = P.speech("application/json", said(), P.Caps(), ask)
        assert status == 502 and json.loads(out) == {"error": P.SERVER_FAILED}, len(more)
        assert f"the server said 200, {len(SPOKEN + more)} bytes" in what
    assert P.speech("application/json", said(), P.Caps(), Ask(200, chunked(SPOKEN, LIST, False)))[0] == 200, \
        "a chunk after the samples that the header counts is no second wav"


@pytest.mark.parametrize("sizes", ["both", "riff"])
def test_a_wav_whose_header_was_written_to_a_stream_is_still_taken(sizes):
    stream = bytearray(SPOKEN)
    stream[4:8] = b"\xff" * 4
    if sizes == "both":
        at = stream.index(b"data") + 4
        stream[at:at + 4] = b"\xff" * 4
    status, _, out, _ = P.speech("application/json", said(), P.Caps(), Ask(200, bytes(stream)))
    assert status == 200 and out == SPOKEN, "its samples, under a header that says their length"


@pytest.mark.parametrize("name, body", [
    ("stereo", wav(0.5, rate=24000, channels=2)),
    ("8 bit", wav(0.5, rate=24000, width=1)),
    ("no samples", wav(0.0, rate=24000)),
    ("a rate under the least", wav(0.5, rate=P.LINE_RATES[0] - 1)),
    ("a rate over the most", wav(0.5, rate=P.LINE_RATES[1] + 1)),
    ("a header and no more", SPOKEN[:44]),
    ("cut in its header", SPOKEN[:30]),
])
def test_speech_takes_back_only_a_wav_of_mono_16_bit_samples(name, body):
    got, ctype, out, what = P.speech("application/json", said(), P.Caps(), Ask(200, body))
    assert got == 502 and json.loads(out) == {"error": P.SERVER_FAILED}, name


@pytest.mark.parametrize("rate", [P.LINE_RATES[0], 24000, P.LINE_RATES[1]])
def test_speech_takes_a_line_back_at_the_rates_a_voice_is_said_at(rate):
    spoken = wav(0.5, rate=rate)
    assert P.speech("application/json", said(), P.Caps(), Ask(200, spoken))[:3] == (200, "audio/wav", spoken)


def test_speech_takes_a_line_of_exactly_the_longest():
    ask = Ask()
    assert P.speech("application/json", said("x" * P.SPEECH_MAX), P.Caps(), ask)[0] == 200 and len(ask.calls) == 1


@pytest.mark.parametrize("status, body", [
    (500, f"Traceback (most recent call last): {SECRET}".encode()),
    (200, f"not a wav, and it names {SECRET}".encode()),
    (404, json.dumps({"detail": SECRET}).encode()),
    (500, SPOKEN),
    (0, b""),
])
def test_speech_says_one_fixed_line_when_the_server_fails(status, body):
    got, ctype, out, what = P.speech("application/json", said(), P.Caps(), Ask(status, body))
    assert got == 502 and json.loads(out) == {"error": P.SERVER_FAILED}
    assert "Users" not in out.decode() and "Users" not in what


# ---- transcriptions: only the file's samples go on

def test_transcriptions_sends_on_only_the_files_samples_in_a_wav_of_its_own():
    answer = {"text": " hello there ", "segments": [{"start": 0.0, "text": "hello there"}], "language": "en",
              "path": SECRET}
    ask = Ask(200, json.dumps(answer).encode())
    dirty = WAV + b"LIST\x10\x00\x00\x00after-the-samples" + SECRET.encode()
    ctype, body = form([("model", None, b"some/other-model"), ("file", "chunk-1.wav", dirty),
                        ("context", None, SECRET.encode()), ("response_format", None, b"verbose_json"),
                        ("language", None, b"de")])
    status, out_type, out, what = P.transcriptions(ctype, body, P.Caps(), ask)
    assert (status, out_type) == (200, "application/json")
    assert json.loads(out) == {"text": " hello there "}, "one field, written by the proxy"
    (path, sent_type, sent, limit), = ask.calls
    assert (path, limit) == ("/v1/audio/transcriptions", P.JSON_IN_MAX)
    parts = unform(sent_type, sent)
    assert [n for n, _ in parts] == ["file", "model", "response_format"]
    assert parts[0][1] == wav(1.0) == P.as_wav(pcm(32000)), "the samples, under a header the proxy wrote"
    assert parts[1][1] == P.HEAR_MODEL.encode() and parts[2][1] == b"json"
    for dropped in (b"other-model", b"after-the-samples", b"Users", b"verbose_json", b"LIST"):
        assert dropped not in sent
    assert "hello" not in what


def test_a_chunk_with_a_chunk_of_its_own_before_the_samples_loses_it():
    riff = bytearray(WAV)
    extra = b"LIST" + (26).to_bytes(4, "little") + b"INFOISFT" + (14).to_bytes(4, "little") + b"smuggled-words"
    at = riff.index(b"data")
    riff[at:at] = extra
    riff[4:8] = (len(riff) - 8).to_bytes(4, "little")
    ask = Ask(200, b'{"text": "ok"}')
    assert P.transcriptions(*form([("file", "c.wav", bytes(riff))]), P.Caps(), ask)[0] == 200
    assert b"smuggled" not in ask.calls[0][2] and unform(*ask.calls[0][1:3])[0][1] == WAV


def test_of_two_parts_named_file_the_first_is_the_one():
    ask = Ask(200, b'{"text": "ok"}')
    assert P.transcriptions(*form([("file", "a.wav", wav(1.0)), ("file", "b.wav", wav(2.0))]), P.Caps(), ask)[0] == 200
    assert unform(*ask.calls[0][1:3])[0][1] == wav(1.0)


NOT_A_CHUNK = {
    "not a form": ("application/json", form([("file", "c.wav", WAV)])[1]),
    "no file part": form([("model", None, b"m"), ("upload", "c.wav", WAV)]),
    "a file that is no wav": form([("file", "c.wav", b"hello, this is not audio at all, it is text")]),
    "8 kHz": form([("file", "c.wav", wav(1.0, rate=8000))]),
    "48 kHz": form([("file", "c.wav", wav(1.0, rate=48000))]),
    "stereo": form([("file", "c.wav", wav(1.0, channels=2))]),
    "8 bit": form([("file", "c.wav", wav(1.0, width=1))]),
    "no samples": form([("file", "c.wav", wav(0.0))]),
    "too long": form([("file", "c.wav", wav(P.CHUNK_S + 0.001))]),
    "no closing boundary": (form([("file", "c.wav", WAV)])[0], form([("file", "c.wav", WAV)])[1][:-4] + b"\r\n"),
    "cut short": (form([("file", "c.wav", WAV)])[0], form([("file", "c.wav", WAV)])[1][:-6]),
    "words before its boundary": (form([("file", "c.wav", WAV)])[0], b"words\r\n" + form([("file", "c.wav", WAV)])[1]),
    "another boundary": ("multipart/form-data; boundary=someOtherBoundary", form([("file", "c.wav", WAV)])[1]),
    "no boundary": ("multipart/form-data", form([("file", "c.wav", WAV)])[1]),
    "a part with no blank line": ("multipart/form-data; boundary=b",
                                  b'--b\r\nContent-Disposition: form-data; name="file"\r\n--b--\r\n'),
}


@pytest.mark.parametrize("name", NOT_A_CHUNK)
def test_transcriptions_refuses_what_is_not_one_chunk_and_asks_the_server_nothing(name):
    ask, caps = Ask(200, b'{"text": "x"}'), P.Caps()
    status, ctype, out, what = P.transcriptions(*NOT_A_CHUNK[name], caps, ask)
    assert status == 400 and ask.calls == [] and not caps.spent["seconds"]
    assert "file" in json.loads(out)["error"]


def test_transcriptions_takes_a_chunk_as_long_as_the_bridge_cuts_one():
    ask = Ask(200, b'{"text": "ok"}')
    assert P.transcriptions(*form([("file", "c.wav", wav(calls.CHUNK_MAX))]), P.Caps(), ask)[0] == 200
    assert P.transcriptions(*form([("file", "c.wav", wav(P.CHUNK_S))]), P.Caps(), ask)[0] == 200


@pytest.mark.parametrize("status, body", [
    (500, f"Traceback (most recent call last): {SECRET}".encode()),
    (200, f"not json, and it names {SECRET}".encode()),
    (200, json.dumps([SECRET]).encode()),
    (200, json.dumps({"text": 5, "path": SECRET}).encode()),
    (200, json.dumps({"words": SECRET}).encode()),
    (200, b"[" * 6000),
    (500, json.dumps({"text": f"an error that parses, and names {SECRET}"}).encode()),
    (0, b""),
])
def test_transcriptions_says_one_fixed_line_when_the_server_fails(status, body):
    got, ctype, out, what = P.transcriptions(*form([("file", "c.wav", WAV)]), P.Caps(), Ask(status, body))
    assert got == 502 and json.loads(out) == {"error": P.SERVER_FAILED}
    assert "Users" not in out.decode() and "Users" not in what


def test_a_long_text_is_cut():
    ask = Ask(200, json.dumps({"text": "w" * (P.TEXT_MAX + 50)}).encode())
    out = P.transcriptions(*form([("file", "c.wav", WAV)]), P.Caps(), ask)[2]
    assert json.loads(out) == {"text": "w" * P.TEXT_MAX}


# ---- what an hour may cost

def test_an_hours_characters_are_counted_here():
    clock, ask = Clock(), Ask()
    caps = P.Caps(clock)
    lines = P.CHARS_PER_HOUR // P.SPEECH_MAX
    for _ in range(lines):
        assert P.speech("application/json", said("x" * P.SPEECH_MAX), caps, ask)[0] == 200
        clock.now += P.HOUR_S / 2 / lines       # all in half an hour
    asked = len(ask.calls)
    status, _, out, _ = P.speech("application/json", said("y"), caps, ask)
    assert status == 429 and len(ask.calls) == asked, "refused before the server is asked"
    clock.now = 1000.0 + P.HOUR_S - 1
    assert P.speech("application/json", said("y"), caps, ask)[0] == 429
    clock.now = 1000.0 + P.HOUR_S
    assert P.speech("application/json", said("y"), caps, ask)[0] == 200, "the first line is an hour old"


def test_an_hours_audio_is_counted_here():
    clock, ask = Clock(), Ask(200, b'{"text": "ok"}')
    caps = P.Caps(clock)
    chunk = form([("file", "c.wav", wav(P.CHUNK_S))])
    chunks = int(P.AUDIO_S_PER_HOUR // P.CHUNK_S)
    for _ in range(chunks):
        assert P.transcriptions(*chunk, caps, ask)[0] == 200
        clock.now += P.HOUR_S / 2 / chunks      # all in half an hour
    asked = len(ask.calls)
    assert P.transcriptions(*form([("file", "c.wav", wav(0.5))]), caps, ask)[0] == 429 and len(ask.calls) == asked
    clock.now = 1000.0 + P.HOUR_S
    assert P.transcriptions(*form([("file", "c.wav", wav(0.5))]), caps, ask)[0] == 200


def test_a_refused_amount_is_not_counted():
    caps = P.Caps()
    assert caps.take("chars", 8, 10, 1) and not caps.take("chars", 5, 10, 1)
    assert caps.take("chars", 2, 10, 1) and not caps.take("chars", 1, 10, 1)


def test_a_take_costs_at_least_the_least_and_caps_keeps_no_more_entries_than_fit():
    caps = P.Caps(Clock())
    assert [caps.take("k", 0.001, 10, 2) for _ in range(7)] == [True] * 5 + [False] * 2
    assert len(caps.spent["k"]) == 5 and sum(a for _, a in caps.spent["k"]) == 10
    assert caps.take("big", 7, 10, 2) and not caps.take("big", 4, 10, 2), "more than the least costs what it is"
    assert caps.take("big", 3, 10, 2)


def test_an_hour_holds_so_many_chunks_however_short(monkeypatch):
    monkeypatch.setattr(P, "AUDIO_S_PER_HOUR", 1800.0)      # a real hour's 108,000 take a minute and more
    clock, ask = Clock(), Ask(200, b'{"text": "ok"}')
    caps = P.Caps(clock)
    one_sample = form([("file", "c.wav", P.as_wav(pcm(2)))])
    most = int(P.AUDIO_S_PER_HOUR / P.CHUNK_LEAST_S)
    assert most == 1800
    for _ in range(most):
        assert P.transcriptions(*one_sample, caps, ask)[0] == 200
    assert P.transcriptions(*one_sample, caps, ask)[0] == 429, "the 1801st one-sample chunk"
    assert len(ask.calls) == most == len(caps.spent["seconds"]), "the server is asked no more, and no more is kept"
    clock.now += P.HOUR_S
    assert P.transcriptions(*one_sample, caps, ask)[0] == 200


def test_an_hour_holds_so_many_lines_however_short(monkeypatch):
    monkeypatch.setattr(P, "CHARS_PER_HOUR", 36000)
    clock, ask = Clock(), Ask()
    caps = P.Caps(clock)
    most = P.CHARS_PER_HOUR // P.LINE_LEAST
    assert most == 1800
    for _ in range(most):
        assert P.speech("application/json", said("y"), caps, ask)[0] == 200
    assert P.speech("application/json", said("y"), caps, ask)[0] == 429, "the 1801st one-character line"
    assert len(ask.calls) == most == len(caps.spent["chars"])
    clock.now += P.HOUR_S
    assert P.speech("application/json", said("y"), caps, ask)[0] == 200


def test_a_chunk_and_a_line_over_the_least_cost_what_they_are():
    caps, ask = P.Caps(), Ask(200, b'{"text": "ok"}')
    assert P.transcriptions(*form([("file", "c.wav", wav(3.0))]), caps, ask)[0] == 200
    assert P.speech("application/json", said("x" * 100), caps, Ask())[0] == 200
    assert [a for _, a in caps.spent["seconds"]] == [3.0] and [a for _, a in caps.spent["chars"]] == [100]


def test_speech_and_audio_are_counted_apart():
    caps, ask = P.Caps(), Ask(200, b'{"text": "ok"}')
    assert caps.take("chars", P.CHARS_PER_HOUR, P.CHARS_PER_HOUR, 1)
    assert P.speech("application/json", said(), caps, Ask())[0] == 429
    assert P.transcriptions(*form([("file", "c.wav", WAV)]), caps, ask)[0] == 200, "an hour's speech spent, none of its audio"
    caps = P.Caps()
    assert caps.take("seconds", P.AUDIO_S_PER_HOUR, P.AUDIO_S_PER_HOUR, 1)
    assert P.transcriptions(*form([("file", "c.wav", WAV)]), caps, ask)[0] == 429
    assert P.speech("application/json", said(), caps, Ask())[0] == 200


# ---- the proxy on a port: what it bounds before it reads

@pytest.fixture
def proxy():
    made = []

    def start(ask=None, caps=None, log=None):
        ask = ask or Ask()
        handler = type("H", (P.Handler,), {"caps": caps or P.Caps(), "ask": ask, "log": log or P.Log()})
        server = P.Server(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        made.append(server)
        return server.server_address[1], ask, handler.caps

    yield start
    for server in made:
        server.shutdown()
        server.server_close()


def raw(port, data: bytes, wait=3.0, more=None) -> tuple[bytes, bool, float]:
    """Send DATA on a new connection. -> (what came back, whether the proxy
    closed it within WAIT, the seconds that took). MORE(sock, got so far) may
    send again once the first answer's headers are in."""
    t0 = time.monotonic()
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
        s.sendall(data)
        got, closed = b"", False
        while True:
            try:
                piece = s.recv(65536)
            except TimeoutError:
                break
            except ConnectionError:
                closed = True
                break
            if not piece:
                closed = True
                break
            got += piece
            if more is not None and got.endswith(b"\r\n\r\n"):
                more, send = None, more
                send(s, got)
        return got, closed, time.monotonic() - t0


def post(port, path, ctype, body, method="POST") -> tuple[int, str, bytes]:
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=body, headers={"Content-Type": ctype} if ctype else {})
        r = conn.getresponse()
        return r.status, r.getheader("Content-Type") or "", r.read()
    finally:
        conn.close()


def head(path, length=None, method="POST", extra="") -> bytes:
    lines = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1"]
    if length is not None:
        lines.append(f"Content-Length: {length}")
    return ("\r\n".join(lines) + "\r\n" + extra + "\r\n").encode()


def test_both_doors_answer_over_the_wire(proxy):
    port, ask, _ = proxy()
    assert post(port, "/v1/audio/speech", "application/json", said()) == (200, "audio/wav", SPOKEN)
    ask.body = b'{"text": "heard you", "language": "en"}'
    status, ctype, out = post(port, "/v1/audio/transcriptions", *form([("file", "c.wav", WAV)]))
    assert (status, ctype, json.loads(out)) == (200, "application/json", {"text": "heard you"})
    assert [c[0] for c in ask.calls] == ["/v1/audio/speech", "/v1/audio/transcriptions"]


@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/models"), ("POST", "/v1/models"), ("DELETE", "/v1/models"), ("GET", "/v1/audio/voices"),
    ("POST", "/v1/audio/separations"), ("POST", "/v1/audio/speech?voice=luke"), ("POST", "/v1/audio/speech/"),
    ("POST", "/v1/audio/transcriptions/x"), ("POST", "//v1/audio/speech"), ("POST", "/"),
    ("GET", "/v1/audio/speech"), ("PUT", "/v1/audio/speech"), ("DELETE", "/v1/audio/transcriptions"),
    ("PATCH", "/v1/audio/speech"), ("OPTIONS", "/v1/audio/speech"), ("HEAD", "/v1/models"),
])
def test_every_other_path_and_method_is_404_with_its_body_unread(proxy, method, path):
    port, ask, caps = proxy()
    got, closed, took = raw(port, head(path, 100000, method))       # a body is promised and never sent
    assert got.startswith(b"HTTP/1.1 404 ") and closed and took < 2.0, "answered without waiting for the body"
    assert ask.calls == [] and caps.flying == 0


@pytest.mark.parametrize("method", ["BREW", "TRACE", "CONNECT", "post", "Post"])
@pytest.mark.parametrize("extra", ["", "Expect: 100-continue\r\n"])
def test_a_method_the_proxy_does_not_name_is_404_as_any_other(proxy, capsys, method, extra):
    port, ask, caps = proxy()
    got, closed, took = raw(port, head("/v1/audio/speech", 100000, method, extra))    # a body promised, never sent
    assert got.startswith(b"HTTP/1.1 404 ") and closed and took < 2.0 and ask.calls == [] and caps.flying == 0
    assert got.endswith(b'{"error": "no such door"}') and method.encode() not in got.split(b"\r\n\r\n")[1]
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and " - 404 another method: no such door (" in err and method not in err


# Each is sent with nothing after what http.server reads of it: a close with bytes unread can lose the answer.
NOT_A_REQUEST = {
    "one word": (b"sesame\r\n", 400),
    "four words": (b"POST /v1/audio/speech HTTP/1.1 sesame\r\n", 400),
    "a version that is none": (b"POST /v1/audio/speech sesame/1.1\r\n", 400),
    "a version of the future": (b"POST /sesame HTTP/3.0\r\n", 505),
    "a line too long": ((b"POST /" + b"sesame" * 11000)[:65537], 414),
    "too many headers": (b"POST /v1/audio/speech HTTP/1.1\r\n" + b"X-Sesame: 1\r\n" * 101, 431),
}


@pytest.mark.parametrize("name", NOT_A_REQUEST)
def test_what_is_no_request_gets_one_fixed_line_and_none_of_its_own_words(proxy, capsys, name):
    sent, code = NOT_A_REQUEST[name]
    port, ask, caps = proxy()
    got, closed, took = raw(port, sent)
    fixed = b'{"error": "not a request"}'           # http.server's own page quotes the request
    assert got.endswith(fixed) and b"esame" not in got
    # python 3.13 sends no status line when it read no version; 3.14 sends one
    assert got == fixed or got.startswith(f"HTTP/1.1 {code} ".encode()), got[:80]
    assert closed and took < 2.0 and ask.calls == [] and caps.flying == 0
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and f" - {code} not a request (" in err and "esame" not in err


@pytest.mark.parametrize("path", [P.SPEECH_PATH, P.HEAR_PATH])
@pytest.mark.parametrize("extra", ["", "Content-Length: -5\r\n", "Content-Length: abc\r\n", "Content-Length: +5\r\n",
                                   "Content-Length: 5, 5\r\n", "Transfer-Encoding: chunked\r\n",
                                   "Content-Length: 5\r\nTransfer-Encoding: chunked\r\n"])
def test_a_request_that_does_not_say_its_length_is_refused_unread(proxy, path, extra):
    port, ask, caps = proxy()
    got, closed, took = raw(port, head(path, extra=extra))
    assert got.startswith(b"HTTP/1.1 411 ") and closed and took < 2.0
    assert ask.calls == [] and caps.flying == 0


@pytest.mark.parametrize("path, cap", [(P.SPEECH_PATH, P.SPEECH_BODY_MAX), (P.HEAR_PATH, P.FORM_MAX)])
def test_a_body_over_its_routes_cap_is_refused_unread(proxy, path, cap):
    port, ask, caps = proxy()
    got, closed, took = raw(port, head(path, cap + 1))
    assert got.startswith(b"HTTP/1.1 413 ") and closed and took < 2.0
    assert ask.calls == [] and caps.flying == 0


def test_go_on_is_never_said_to_a_request_the_gate_refuses(proxy):
    port, ask, _ = proxy()
    got, closed, _ = raw(port, head(P.SPEECH_PATH, P.SPEECH_BODY_MAX + 1, extra="Expect: 100-continue\r\n"))
    assert got.startswith(b"HTTP/1.1 413 ") and b"100 Continue" not in got and closed
    got, closed, _ = raw(port, head("/v1/models", 10, extra="Expect: 100-continue\r\n"))
    assert got.startswith(b"HTTP/1.1 404 ") and b"100 Continue" not in got and closed and ask.calls == []


def test_go_on_is_said_to_a_request_the_gate_lets_in(proxy):
    port, ask, _ = proxy()
    body = said("after the go-on")
    got, closed, _ = raw(port, head(P.SPEECH_PATH, len(body), extra="Expect: 100-continue\r\n"),
                         more=lambda s, got: s.sendall(body))
    assert got.startswith(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 ") and got.endswith(SPOKEN) and closed
    assert json.loads(ask.calls[0][2])["input"] == "after the go-on"


def test_a_body_that_does_not_come_whole_in_time_ends_the_connection(proxy, monkeypatch):
    monkeypatch.setattr(P, "READ_S", 0.3)
    port, ask, caps = proxy()
    got, closed, took = raw(port, head(P.SPEECH_PATH, 100) + b'{"input": ')
    assert got == b"" and closed and took < 2.0, "no answer, and no wait for the rest"
    assert ask.calls == [] and caps.flying == 0, "its place in flight is given back"


def test_headers_that_do_not_come_whole_in_time_end_the_connection(proxy, monkeypatch):
    monkeypatch.setattr(P, "READ_S", 0.3)
    port, ask, caps = proxy()
    got, closed, took = raw(port, b"POST /v1/audio/speech HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Le")
    assert got == b"" and closed and took < 2.0 and ask.calls == []
    got, closed, took = raw(port, b"")
    assert got == b"" and closed and took < 2.0, "a connection that says nothing is ended too"


def test_a_request_in_time_is_not_ended_by_the_headers_clock(proxy, monkeypatch):
    monkeypatch.setattr(P, "READ_S", 0.3)
    port, ask, _ = proxy()
    ask.hold = threading.Event()
    done = []
    t = threading.Thread(target=lambda: done.append(post(port, P.SPEECH_PATH, "application/json", said())))
    t.start()
    assert ask.inside.acquire(timeout=5)
    time.sleep(0.6)                     # the server takes longer than READ_S
    ask.hold.set()
    t.join(5)
    assert done and done[0][0] == 200 and done[0][2] == SPOKEN


def test_requests_in_flight_have_a_limit(proxy):
    port, ask, caps = proxy()
    ask.hold = threading.Event()
    done = []
    threads = [threading.Thread(target=lambda: done.append(post(port, P.SPEECH_PATH, "application/json", said())))
               for _ in range(P.IN_FLIGHT)]
    for t in threads:
        t.start()
    for _ in threads:
        assert ask.inside.acquire(timeout=5)
    assert caps.flying == P.IN_FLIGHT
    status, _, out = post(port, P.SPEECH_PATH, "application/json", said())
    assert status == 429 and json.loads(out) == {"error": "busy"} and len(ask.calls) == P.IN_FLIGHT
    ask.hold.set()
    for t in threads:
        t.join(5)
    assert [d[0] for d in done] == [200] * P.IN_FLIGHT and caps.flying == 0
    assert post(port, P.SPEECH_PATH, "application/json", said())[0] == 200


def test_a_request_that_fails_inside_gives_its_place_back(proxy):
    def boom(path, ctype, body, limit):
        raise RuntimeError(f"a fault that names {SECRET}")

    port, _, caps = proxy(ask=boom)
    got, closed, _ = raw(port, head(P.SPEECH_PATH, len(said())) + said())
    assert b"Users" not in got and closed and caps.flying == 0


def test_open_connections_have_a_limit(monkeypatch, proxy):
    monkeypatch.setattr(P, "CONNS_MAX", 2)
    port, ask, _ = proxy()
    idle = [socket.create_connection(("127.0.0.1", port), timeout=3) for _ in range(2)]
    time.sleep(0.2)
    body = said()
    got, closed, took = raw(port, head(P.SPEECH_PATH, len(body)) + body)
    assert got == b"" and closed and took < 2.0 and ask.calls == [], "one more is closed as it arrives"
    for s in idle:
        s.close()
    time.sleep(0.3)
    assert post(port, P.SPEECH_PATH, "application/json", body)[0] == 200


def test_the_log_says_sizes_and_never_a_word(proxy, capsys):
    port, _, _ = proxy()
    post(port, P.SPEECH_PATH, "application/json", said("open sesame"))
    raw(port, head("/a-path-with-sesame-in-it", 0))
    raw(port, head(P.SPEECH_PATH, 5, "BREW-sesame") + b"hello")
    raw(port, head("/a-path-with-sesame-in-it", 5, "BREW-sesame", "Expect: 100-continue\r\n"))
    raw(port, head("/v1/models", 0, "GET"))
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert "/v1/audio/speech 200 11 chars" in err and " - 404 POST: no such door (" in err
    assert err.count(" - 404 another method: no such door (") == 2 and " - 404 GET: no such door (" in err
    assert "sesame" not in err and "BREW" not in err and err.count("\n") == 5


def test_a_method_of_the_callers_own_with_expect_leaves_nothing_in_the_log(proxy, capsys):
    port, ask, _ = proxy()
    method = b"EVIL\x1b[2J\x1b]0;owned\x07" + b"A" * 60000        # measured at 60082 bytes a line
    got, closed, _ = raw(port, method + b" /x HTTP/1.1\r\nExpect: 100-continue\r\n\r\n")
    assert got.startswith(b"HTTP/1.1 404 ") and b"100 Continue" not in got and closed and ask.calls == []
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and len(err) < 100 and " - 404 another method: no such door (" in err
    assert "\x1b" not in err and "\x07" not in err and "EVIL" not in err and "AAAA" not in err


def test_the_log_takes_so_many_lines_a_minute_and_counts_the_rest(capsys):
    clock = Clock()
    log = P.Log(clock)
    for n in range(P.LOG_LINES_PER_MIN + 500):
        log.line(f"line {n}")
        clock.now += 0.01
    err = capsys.readouterr().err
    assert err.count("\n") == P.LOG_LINES_PER_MIN and f"line {P.LOG_LINES_PER_MIN - 1}\n" in err
    assert f"line {P.LOG_LINES_PER_MIN}\n" not in err and "counted" not in err
    clock.now = 1000.0 + 59.9
    log.line("still the first minute")
    assert capsys.readouterr().err == ""
    clock.now = 1000.0 + 60.0
    log.line("the next minute")
    count, line = capsys.readouterr().err.splitlines()
    assert count.endswith(" 501 lines before this one were counted, not written") and line.endswith(" the next minute")
    for n in range(P.LOG_LINES_PER_MIN):
        log.line("more")
    assert capsys.readouterr().err.count("\n") == P.LOG_LINES_PER_MIN - 1, "the minute began with the line after the count"
    clock.now += 60.0
    log.line("a third minute")
    assert capsys.readouterr().err.count("\n") == 2
    clock.now += 60.0
    log.line("a quiet minute after it")
    assert capsys.readouterr().err.count("\n") == 1, "nothing was counted, so no count is written"


def test_a_line_of_the_log_is_cut_and_holds_printable_ascii_only(capsys):
    P.Log().line("a\x1b[2Jb\x07c\nd\re\u00e9f\x7fg " + "w" * 500)
    err = capsys.readouterr().err
    assert err.endswith("\n") and len(err) == P.LOG_LINE_MAX + 1 and err.count("\n") == 1
    assert " a?[2Jb?c?d?e?f?g www" in err and err[:-1].isascii() and err[:-1].isprintable()


def test_a_flood_of_refused_requests_leaves_the_log_under_a_number(proxy, capsys):
    clock = Clock()
    port, ask, _ = proxy(log=P.Log(clock))
    flood = P.LOG_LINES_PER_MIN + 80

    def one():
        raw(port, b"B" * 300 + b" /" + b"p" * 300 + b" HTTP/1.1\r\nExpect: 100-continue\r\n\r\n")

    for _ in range(flood // 8):
        threads = [threading.Thread(target=one) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == P.LOG_LINES_PER_MIN and "BBB" not in err and "ppp" not in err
    assert len(err.encode()) <= P.LOG_LINES_PER_MIN * (P.LOG_LINE_MAX + 1) == 19320, "a minute of the log, in bytes"
    clock.now += 60.0
    one()
    time.sleep(0.2)
    assert capsys.readouterr().err.splitlines()[0].endswith(" 80 lines before this one were counted, not written")


def test_an_answer_the_caller_does_not_take_still_has_its_line(proxy, capsys, monkeypatch):
    monkeypatch.setattr(P, "READ_S", 0.5)
    big = wav(80.0, rate=48000)                                 # 7.7 MB: more than a socket holds unread
    assert 4 << 20 < len(big) <= P.WAV_OUT_MAX
    port, ask, caps = proxy(ask=Ask(200, big))
    body = said("a line never listened to")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.sendall(head(P.SPEECH_PATH, len(body)) + body)
        deadline = time.monotonic() + 5
        while caps.flying or not ask.calls:                     # asked, and its place in flight given back
            assert time.monotonic() < deadline
            time.sleep(0.02)
        time.sleep(1.2)                                         # READ_S, and more: nothing is read
        err = capsys.readouterr().err
    assert err.count("\n") == 1 and "; the answer was not taken (" in err, err
    assert f"{P.SPEECH_PATH} 200 24 chars, {len(big)} bytes back" in err
    assert caps.flying == 0 and len(caps.spent["chars"]) == 1, "the hour was charged, and the log says so"
    assert post(port, P.SPEECH_PATH, "application/json", body)[0] == 200, "the connection's place came back"


def test_a_fault_inside_is_the_fixed_502_and_one_line_naming_its_kind_only(proxy, capsys):
    """It answered nothing, and the bridge's curl asked again."""
    def boom(path, ctype, body, limit):
        raise RuntimeError(f"a fault that names {SECRET}")

    port, _, caps = proxy(ask=boom)
    got, closed, took = raw(port, head(P.SPEECH_PATH, len(said())) + said())
    assert got.startswith(b"HTTP/1.1 502 ") and got.endswith(json.dumps({"error": P.SERVER_FAILED}).encode())
    assert closed and took < 2.0 and SECRET.encode() not in got and b"RuntimeError" not in got
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and f" {P.SPEECH_PATH} 502 a fault inside (RuntimeError) (" in err
    assert "Users" not in err and SECRET not in err
    assert caps.flying == 0 and len(caps.spent["chars"]) == 1, "its place came back; the hour was charged before the fault"


def test_a_fault_outside_a_request_is_still_one_line_naming_its_kind(proxy, capsys, monkeypatch):
    def boom(self):
        raise RuntimeError(f"a fault that names {SECRET}")

    monkeypatch.setattr(P.Handler, "gate", boom)
    port, _, _ = proxy()
    got, closed, _ = raw(port, head(P.SPEECH_PATH, len(said())) + said())
    assert got == b"" and closed
    time.sleep(0.2)
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and err.endswith(" a connection failed (RuntimeError)\n") and SECRET not in err


# ---- the demo's own numbers, and its own requests

def test_each_number_is_the_demos_own():
    longest = max(len(democall.GREETING), len(democall.GOODBYE), len(democall.ECHO.format("x" * democall.ECHO_MAX)))
    assert longest <= P.SPEECH_MAX < 2 * longest
    assert P.AUDIO_S_PER_HOUR == democall.CALLS_PER_HOUR * democall.CALL_MAX_S
    assert P.CHARS_PER_HOUR == P.AUDIO_S_PER_HOUR * 20 and P.LINE_LEAST == 20
    shortest = calls.LEAD_IN + calls.MIN_SPEECH + calls.CHUNK_QUIET     # the bridge's shortest chunk, 0.95 s
    assert 0 <= P.CHUNK_LEAST_S - shortest < 0.1 and P.CHUNK_LEAST_S == 1.0, "the least adds 0.05 s to it at most"
    assert (P.LOG_LINES_PER_MIN, P.LOG_LINE_MAX, P.LINE_RATES) == (120, 160, (8000, 48000))
    assert set(P.METHODS) == {m[3:] for m in dir(P.Handler) if m.startswith("do_")}, "the log names what the class names"
    assert P.IN_FLIGHT == 2 * democall.CALLS_MAX and P.CONNS_MAX > P.IN_FLIGHT
    assert calls.CHUNK_MAX <= P.CHUNK_S <= calls.CHUNK_MAX + 5 and P.RATE == calls.IN_RATE
    assert P.FORM_MAX == 44 + int(P.CHUNK_S * P.RATE * P.WIDTH) + 4096 and P.SPEECH_BODY_MAX == 8192
    assert (P.WAV_OUT_MAX, P.JSON_IN_MAX, P.TEXT_MAX, P.READ_S, P.SERVER_S) == (8 << 20, 1 << 16, 2000, 10.0, 120.0)
    assert P.FORM_MAX >= len(form([("file", "chunk-00001.wav", wav(P.CHUNK_S)), ("model", None, b"m" * 200),
                                   ("response_format", None, b"json")], boundary="-" * 70)[1])
    assert P.SPEECH_BODY_MAX >= len(json.dumps({"model": "m" * 200, "input": "\u00e9" * P.SPEECH_MAX,
                                                "voice": "af_sky", "response_format": "wav"}))
    assert P.HEAR_MODEL == stt.MODEL_DEFAULTS["mlx-audio"]
    assert P.SPEECH_VOICE == dc_env.DEFAULT_VOICE and calls.KOKORO_ID.match(P.SPEECH_VOICE)
    assert P.SPEECH_MODEL == "mlx-community/Kokoro-82M-bf16" and "Kokoro" in calls.KOKORO_MODEL
    assert P.SERVER == ("127.0.0.1", 8890) and (P.HOST, P.PORT) == ("127.0.0.1", 8895)
    assert {"TTS", "TTS_URL", "KOKORO_URL", "STT_URL"} <= demo.ALLOWED, "the demo can be pointed at the proxy"


@pytest.mark.skipif(not shutil.which("curl"), reason="no curl here")
def test_the_bridges_own_hearing_request_is_answered(proxy, tmp_path):
    port, ask, _ = proxy(ask=Ask(200, b'{"text": "can you hear me", "language": "en"}'))
    chunk = tmp_path / "chunk-00001.wav"
    chunk.write_bytes(wav(calls.CHUNK_MAX))
    log = []
    url = f"mlx-audio+http://127.0.0.1:{port}{P.HEAR_PATH}"
    assert stt.transcribe(str(chunk), url, None, log.append) == "can you hear me", log
    assert unform(*ask.calls[0][1:3])[0][1] == wav(calls.CHUNK_MAX)


@pytest.mark.skipif(not shutil.which("curl"), reason="no curl here")
def test_the_bridges_own_speech_request_is_answered(proxy):
    port, ask, _ = proxy()
    body = {"model": calls.KOKORO_MODEL, "input": democall.GREETING, "voice": dc_env.DEFAULT_VOICE,
            "response_format": "wav"}                           # calls.tts_pcm48's own, for a kokoro id
    r = subprocess.run(["curl", "-s", "-m", "120", f"http://127.0.0.1:{port}{P.SPEECH_PATH}",
                        "-H", "Content-Type: application/json", "-d", json.dumps(body)],
                       capture_output=True, timeout=130)
    assert r.returncode == 0 and r.stdout == SPOKEN
    assert json.loads(ask.calls[0][2])["input"] == democall.GREETING


def test_the_proxy_loads_the_standard_library_only():
    code = ("import sys; import sessionphone.bridge.demoproxy; "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in "
            "('numpy', 'aiortc', 'av', 'deltachat_rpc_client', 'deltachat_rpc_server') or "
            "(m.startswith('sessionphone.') and m not in ('sessionphone.bridge', 'sessionphone.bridge.demoproxy'))))")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "[]", r.stdout + r.stderr


def test_it_takes_no_argument(monkeypatch):
    def never(*args, **kw):
        raise AssertionError("it began to listen")

    monkeypatch.setattr(P, "Server", never)     # main() with this refusal gone would serve for real
    monkeypatch.setattr(sys, "argv", ["demoproxy", "9999"])
    with pytest.raises(SystemExit) as e:
        P.main()
    assert "no argument" in str(e.value)
