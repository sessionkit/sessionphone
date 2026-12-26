"""The demo's side of its gate (bridge/demoroad.py): it goes online by our
gate or not at all, and its answer to a call names the relay alone.

The gate here is the real one, on a port of this machine's choosing. The
relay's IMAP server is a stand-in over a socket pair. Nothing leaves this
machine.
"""
import asyncio
import datetime
import socket
import ssl
import threading
import time
import types

import anyport
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from sessionphone.bridge import calls, demo, democall, demogate, demoroad

R = demoroad
RELAY = "relay.example"
USER, PASSWORD = f"abc123@{RELAY}", "s3cret-word"
SELF = "100.64.0.7"             # an address of this machine's that no answer may name


class Account:
    def __init__(self, how="keeps", rows=None, configured=True):
        self.config, self.how, self.configured, self.asked = {}, how, configured, 0
        self.rows = [{"addr": USER, "password": PASSWORD}] if rows is None else rows

    def is_configured(self):
        return self.configured

    def list_transports(self):
        self.asked += 1
        return self.rows

    def set_config(self, key, value):
        if self.how == "raises":
            raise RuntimeError(PASSWORD)
        if self.how != key:
            self.config[key] = value

    def get_config(self, key):
        return self.config.get(key)


# ---- DC_GATE

@pytest.mark.parametrize("value", ["", "8896", "127.0.0.1", "127.0.0.1:0", "127.0.0.1:65536", "127.0.0.1:8896x",
                                   "127.0.0.1:8896\n", "localhost:8896", "0.0.0.0:8896", "100.64.0.1:8896",
                                   "relay.example:8896", "socks5://127.0.0.1:8896"])
def test_the_gate_is_a_port_on_this_machine_or_there_is_none(value):
    with pytest.raises(R.NoRoad, match="DC_GATE"):
        R.gate_of({"DC_GATE": value})
    with pytest.raises(R.NoRoad):
        R.gate_of({})
    assert R.gate_of({"DC_GATE": "127.0.0.1:8896"}) == ("127.0.0.1", demogate.PORT)


# ---- is it ours?

class Other(threading.Thread):
    """A server that is not our gate: it says HELLO, then CODE to a request
    (or to the Nth one, and 2 to the others)."""

    def __init__(self, hello=b"\5\0", code=0, nth=None):
        super().__init__(daemon=True)
        self.hello, self.code, self.nth, self.seen = hello, code, nth, []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.at = self.sock.getsockname()
        self.start()

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.recv(3)
                conn.sendall(self.hello)
                data = conn.recv(300)
                if data:
                    self.seen.append(data)
                    n = len(self.seen)
                    conn.sendall(bytes((5, self.code if self.nth in (None, n) else 2, 0, 1)) + bytes(6))


@pytest.fixture
def looked():
    """What the gate below looked up."""
    return []


@pytest.fixture
def gate(looked):
    """-> the address of a real gate, for a relay whose name no look-up finds."""
    ready, stop = threading.Event(), {}

    async def main():
        async def never(relay, port, kind):
            looked.append((relay, port))
            raise OSError("no such name")
        g = demogate.Gate(RELAY, types.SimpleNamespace(line=lambda text: None), never)
        server = await anyport.listen(g)
        stop["at"], stop["loop"], stop["event"] = server.sockets[0].getsockname(), asyncio.get_running_loop(), asyncio.Event()
        ready.set()
        await stop["event"].wait()
        server.close()
        g.down.close()
    t = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    t.start()
    assert ready.wait(5)
    yield stop["at"]
    stop["loop"].call_soon_threadsafe(stop["event"].set)
    t.join(5)


def test_our_gate_is_taken_and_looks_nothing_up_for_it(gate, looked):
    assert R.not_ours(gate) is None and R.not_ours(gate, RELAY) is None and looked == []


@pytest.mark.parametrize("code", [0, 1, 3, 4, 5, 7])
@pytest.mark.parametrize("nth", [1, 2, 3])
def test_a_server_that_opens_or_tries_any_one_of_the_three_is_not_ours(code, nth):
    other = Other(code=code, nth=nth)
    assert "is not the demo's gate" in R.not_ours(other.at, RELAY)
    assert len(other.seen) == nth
    other.sock.close()


def test_what_the_gate_is_asked():
    other = Other(code=2)
    assert R.not_ours(other.at, RELAY) is None
    assert [d[3:] for d in other.seen] == [
        b"\3\x12gate-check.invalid\3\xe1", b"\1\x64\x40\0\1\1\xbb", b"\3\x0drelay.example\0\x16"]
    other.sock.close()


@pytest.mark.parametrize("hello", [b"\5\xff", b"\5\2", b"HT", b""])
def test_a_server_that_wants_a_login_or_is_no_proxy_is_not_ours(hello):
    other = Other(hello=hello)
    assert "no gate answers" in R.not_ours(other.at)
    other.sock.close()


def test_nothing_there_is_no_gate():
    with socket.create_server(("127.0.0.1", 0)) as s:
        at = s.getsockname()
    assert "no gate answers" in R.not_ours(at)


# ---- core on it

def test_core_is_put_on_the_gate():
    a = Account()
    R.through(a, ("127.0.0.1", 8896))
    assert a.config == {"proxy_url": "socks5://127.0.0.1:8896", "proxy_enabled": "1"}


@pytest.mark.parametrize("how", ["proxy_url", "proxy_enabled", "raises"])
def test_a_core_that_does_not_keep_it_does_not_go_online(how):
    with pytest.raises(R.NoRoad) as got:
        R.through(Account(how), ("127.0.0.1", 8896))
    assert PASSWORD not in str(got.value)


def test_first_asks_the_gate_and_then_tells_core(gate, looked, monkeypatch):
    monkeypatch.setenv("DC_GATE", f"127.0.0.1:{gate[1]}")
    a = Account()
    assert demo.road(a) is None and a.config["proxy_enabled"] == "1" and looked == [(RELAY, 993)]
    new = Account(configured=False, rows=[])        # setup's: it has no login yet
    assert demo.road(new) is None and new.config["proxy_enabled"] == "1"
    other = Other(code=0)
    monkeypatch.setenv("DC_GATE", f"127.0.0.1:{other.at[1]}")
    b = Account()
    assert "is not the demo's gate" in demo.road(b) and b.config == {}
    monkeypatch.delenv("DC_GATE")
    assert "DC_GATE" in demo.road(b) and b.config == {}
    other.sock.close()


@pytest.mark.parametrize("configured", [True, False])
def test_first_asks_for_a_port_of_the_relays_once_it_knows_the_relay(configured, monkeypatch):
    """A gate that opens the relay's port 22 alone is not ours, and only a made account names the relay."""
    other = Other(code=0, nth=3)
    monkeypatch.setenv("DC_GATE", f"127.0.0.1:{other.at[1]}")
    a = Account(configured=configured)
    why = demo.road(a)
    assert ("asked for relay.example port 22" in (why or "")) == configured
    assert len(other.seen) == (3 if configured else 2) and bool(a.config) != configured
    other.sock.close()


@pytest.mark.parametrize("code, starts", [(0, True), (1, True), (2, False), (4, True), (5, True)])
def test_a_gate_for_another_relay_is_said_and_a_relay_that_is_down_is_not(code, starts, monkeypatch):
    """The fourth ask is the relay's own IMAP port. Only a refusal by rule stops the start."""
    other = Other(code=code, nth=4)
    monkeypatch.setenv("DC_GATE", f"127.0.0.1:{other.at[1]}")
    a = Account()
    why = demo.road(a)
    assert other.seen[3][3:] == b"\3\x0drelay.example\3\xe1" and len(other.seen) == 4
    assert (why is None) == starts == bool(a.config)
    if not starts:
        assert "refuses relay.example port 993" in why and "started for another" in why
    other.sock.close()


def test_a_real_gate_for_another_relay_is_said(gate, looked, monkeypatch):
    monkeypatch.setenv("DC_GATE", f"127.0.0.1:{gate[1]}")
    a = Account(rows=[{"addr": "demo@other.example", "password": PASSWORD}])
    why = demo.road(a)
    assert "refuses other.example port 993" in why and PASSWORD not in why and a.config == {} and looked == []


def test_a_gate_that_goes_silent_at_the_last_ask_does_not_stop_the_start(monkeypatch):
    monkeypatch.setattr(R, "ask", lambda *a: (_ for _ in ()).throw(TimeoutError()))
    assert R.refuses(("127.0.0.1", 1), RELAY) is False


# ---- the TURN login

@pytest.mark.parametrize("rows", [[], [{}], [{"addr": USER}], [{"addr": "x", "password": PASSWORD}],
                                  [{"addr": USER, "password": ""}]])
def test_an_account_with_no_login_is_said_with_no_word_of_it(rows):
    with pytest.raises(R.NoRoad, match="core gave no login") as got:
        R.login_of(Account(rows=rows))
    assert PASSWORD not in str(got.value)


GOOD = b'"" (/shared/vendor/deltachat/turn "relay.example:3478:1800000000:q2Ab+/=")'


def test_the_login_in_the_relays_own_words():
    assert R.login_in(GOOD, RELAY) == ("1800000000", "q2Ab+/=")


@pytest.mark.parametrize("said", [
    b"", b'"" (/shared/vendor/deltachat/turn NIL)', GOOD.replace(b"3478", b"53"),
    GOOD.replace(b"relay.example", b"hs1.example"), GOOD.replace(b"relay.example", b"a.relay.example"),
    GOOD.replace(b"relay.example", b"127.0.0.1"), GOOD.replace(b"1800000000", b"never")])
def test_another_server_or_none_is_no_login(said):
    with pytest.raises(R.NoRoad):
        R.login_in(said, RELAY)


class Relay:
    """Turn's reader: hands out logins that end at ENDS, or raises."""

    def __init__(self, *ends):
        self.ends, self.reads = list(ends), []

    def __call__(self, gate, relay, address, password):
        self.reads.append((gate, relay, address, password))
        end = self.ends.pop(0)
        if isinstance(end, Exception):
            raise end
        return GOOD.replace(b"1800000000", str(end).encode())


NOW = 1_800_000_000


def turn(*ends):
    logged, relay, clock = [], Relay(*ends), types.SimpleNamespace(now=NOW)
    t = R.Turn(Account(), ("127.0.0.1", 8896), logged.append, relay, lambda: clock.now)
    return t, relay, clock, logged


def test_a_calls_servers_are_the_gate_with_the_relays_login():
    t, relay, _, logged = turn(NOW + 5 * 86400)
    want = [{"urls": "turn:127.0.0.1:8896?transport=udp", "username": str(NOW + 5 * 86400), "credential": "q2Ab+/="}]
    assert t.servers() == want and t.servers() == want
    assert relay.reads == [(("127.0.0.1", 8896), RELAY, USER, PASSWORD)], "read once and kept"
    assert "good for 120 h" in logged[0] and "q2Ab" not in "".join(logged)


def test_it_is_read_again_in_its_last_day():
    t, relay, clock, _ = turn(NOW + 2 * 86400, NOW + 9 * 86400)
    t.servers()
    clock.now += 86400
    t.servers()
    assert len(relay.reads) == 1
    clock.now += 1
    assert t.servers()[0]["username"] == str(NOW + 9 * 86400) and len(relay.reads) == 2


@pytest.mark.parametrize("error", [OSError(PASSWORD), R.imaplib.IMAP4.error(PASSWORD), R.NoRoad("none named")])
def test_a_read_that_fails_leaves_the_kept_one_until_it_is_too_short_for_a_call(error):
    t, relay, clock, logged = turn(NOW + 86400, error, error)
    t.servers()
    clock.now += 86400 - 900
    assert t.servers()[0]["username"] == str(NOW + 86400)
    clock.now += 1
    with pytest.raises(R.NoRoad) as got:
        t.servers()
    assert PASSWORD not in str(got.value) + "".join(logged) and len(relay.reads) == 3


def test_two_rings_at_once_read_it_once():
    t, relay, _, _ = turn(NOW + 5 * 86400, NOW + 5 * 86400)
    second, read = [], t.read

    def slow(*args):
        t.read = read               # the second ring's own read, if it makes one, ends at once
        ring = threading.Thread(target=lambda: second.append(t.servers()), daemon=True)
        ring.start()
        ring.join(0.3)              # the second ring has asked, and waits for this read
        assert second == []
        return read(*args)
    t.read = slow
    first = t.servers()
    deadline = time.monotonic() + 5
    while not second and time.monotonic() < deadline:
        time.sleep(0.01)
    assert second == [first] and len(relay.reads) == 1


def test_a_login_that_has_ended_is_not_used():
    t, *_ = turn(NOW - 5)
    with pytest.raises(R.NoRoad, match="ended"):
        t.servers()


def imap_server(sock, literal):
    """The relay's IMAP side: a login, the entry, a goodbye."""
    f = sock.makefile("rwb", 0)
    f.write(b"* OK [CAPABILITY IMAP4rev1 METADATA] ready\r\n")
    for line in f:
        tag, verb = line.split()[:2]
        if verb == b"CAPABILITY":
            f.write(b"* CAPABILITY IMAP4rev1 METADATA\r\n")
        if verb == b"LOGIN":
            assert USER.encode() in line and PASSWORD.encode() in line
        if verb == b"GETMETADATA":
            assert line.split(b" ", 2)[2] == b'"" (/shared/vendor/deltachat/turn)\r\n'
            value = GOOD.split(b'"')[3]
            f.write(b'* METADATA "" (/shared/vendor/deltachat/turn {%d}\r\n%s)\r\n' % (len(value), value) if literal
                    else b"* METADATA " + GOOD + b"\r\n")
        f.write(tag + b" OK done\r\n")
        if verb == b"LOGOUT":
            return


@pytest.mark.parametrize("literal", [False, True])
def test_the_entry_is_read_by_imap(literal, monkeypatch):
    ours, theirs = socket.socketpair()
    monkeypatch.setattr(R.Imap, "_create_socket", lambda self, timeout: ours)
    threading.Thread(target=imap_server, args=(theirs, literal), daemon=True).start()
    said = R.read_entry(("127.0.0.1", 1), RELAY, USER, PASSWORD)
    assert R.login_in(said, RELAY) == ("1800000000", "q2Ab+/=")


def test_a_refusal_of_the_gates_goes_nowhere():
    other = Other(code=4)
    with pytest.raises(OSError, match="the gate said 4"):
        R.Imap(other.at, RELAY)
    other.sock.close()


def certificate(name, folder):
    """A key and a certificate for NAME that vouches for itself, in one file."""
    key = ec.generate_private_key(ec.SECP256R1())
    who = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    usage = dict.fromkeys(("content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "crl_sign",
                           "encipher_only", "decipher_only"), False)
    made = (x509.CertificateBuilder().subject_name(who).issuer_name(who).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, **usage), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    path = folder / f"{name}.pem"
    path.write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                     + made.public_bytes(pem))
    return path


@pytest.mark.parametrize("name,trusted,taken", [(RELAY, True, True), (RELAY, False, False), ("other.example", True, False)])
def test_the_password_goes_only_to_a_relay_whose_certificate_holds(name, trusted, taken, tmp_path, monkeypatch):
    """TLS for real, through a gate that opened the way. Another server there gets no login."""
    cert, heard = certificate(name, tmp_path), []
    monkeypatch.setenv("SSL_CERT_FILE", str(cert if trusted else certificate("nobody.example", tmp_path)))
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        conn, _ = listener.accept()
        conn.recv(3)
        conn.sendall(b"\5\0")
        conn.recv(300)
        conn.sendall(b"\5\0\0\1" + bytes(6))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert)
        try:
            with context.wrap_socket(conn, server_side=True) as tls:
                heard.append("a client that took the certificate")
                imap_server(tls, True)
        except OSError:
            conn.close()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    if taken:
        assert R.login_in(R.read_entry(listener.getsockname(), RELAY, USER, PASSWORD), RELAY)[1] == "q2Ab+/="
    else:
        with pytest.raises(ssl.SSLCertVerificationError):
            R.read_entry(listener.getsockname(), RELAY, USER, PASSWORD)
    t.join(5)
    listener.close()
    assert bool(heard) == taken


# ---- the answer

def candidates(relay="77.42.49.41"):
    return ([f"a=candidate:1 1 udp 2130706431 {SELF} 50001 typ host",
             "a=candidate:2 1 udp 2130706431 fd7a:115c:a1e0::1 50002 typ host",
             "a=candidate:3 1 udp 1694498815 203.0.113.9 50003 typ srflx raddr 192.168.1.5 rport 50003"]
            + ([f"a=candidate:4 1 udp 16777215 {relay} 61000 typ relay raddr 127.0.0.1 rport 50004"] if relay else [])
            + ["a=end-of-candidates"])


def answer(*relays):
    lines = ["v=0", "o=- 1 1 IN IP4 0.0.0.0", "s=-", "t=0 0", "a=group:BUNDLE 0 1", "a=msid-semantic:WMS *"]
    for i, relay in enumerate(relays):
        lines += ["m=audio 50001 UDP/TLS/RTP/SAVPF 96", f"c=IN IP4 {SELF}", "a=recvonly",
                  "a=extmap:1 urn:ietf:params:rtp-hdrext:sdes:mid", f"a=mid:{i}", "a=rtcp:9 IN IP4 0.0.0.0", "a=rtcp-mux",
                  "a=rtpmap:96 opus/48000/2", *candidates(relay), "a=ice-ufrag:ab:cd", "a=ice-pwd:0123:4567:89ab",
                  "a=fingerprint:sha-256 AA:BB:CC:DD:EE:FF:00:11", "a=setup:active"]
    return "\r\n".join(lines) + "\r\n"


def test_an_answer_names_the_relays_address_alone():
    got = R.relayed_only(answer("77.42.49.41", "77.42.49.42"))
    for bad in (SELF, "fd7a", "203.0.113.9", "192.168.1.5", "127.0.0.1", "5000"):
        assert bad not in got, bad
    assert got.count("a=candidate:") == 2
    assert "a=candidate:4 1 udp 16777215 77.42.49.41 61000 typ relay raddr 0.0.0.0 rport 0\r\n" in got
    assert "m=audio 61000 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 77.42.49.41\r\n" in got
    assert "c=IN IP4 77.42.49.42\r\n" in got
    kept = [line for line in answer("77.42.49.41", "77.42.49.42").splitlines()
            if not line.startswith(("a=candidate", "m=", "c="))]
    assert [line for line in got.splitlines() if not line.startswith(("a=candidate", "m=", "c="))] == kept


@pytest.mark.parametrize("sdp", [answer(None), answer("77.42.49.41", None), "", "v=0\r\n",
                                 answer("77.42.49.41") + f"a=x-note:{SELF}\r\n",
                                 answer("77.42.49.41").replace("o=- 1 1 IN IP4 0.0.0.0", f"o=- 1 1 IN IP4 {SELF}"),
                                 answer("77.42.49.41") + "a=x-note:fd7a:115c:a1e0::1\r\n"])
def test_an_answer_with_no_relayed_address_or_with_another_left_is_not_sent(sdp):
    with pytest.raises(R.NoRoad):
        R.relayed_only(sdp)


def test_a_real_answers_own_addresses_are_not_in_it():
    """aiortc's own words, with a relayed candidate put beside its host ones."""
    from aiortc import RTCConfiguration, RTCPeerConnection

    async def go():
        a, b = (RTCPeerConnection(RTCConfiguration(iceServers=[])) for _ in range(2))
        a.addTransceiver("audio")
        a.createDataChannel("x")
        await a.setLocalDescription(await a.createOffer())
        await b.setRemoteDescription(a.localDescription)
        await b.setLocalDescription(await b.createAnswer())
        sdp = b.localDescription.sdp
        await a.close()
        await b.close()
        return sdp
    sdp = asyncio.run(go())
    own = {line.split()[4] for line in sdp.splitlines() if line.startswith("a=candidate:")}
    assert own, "this machine has an address, or the test shows nothing"
    with pytest.raises(R.NoRoad):
        R.relayed_only(sdp)
    got = R.relayed_only(sdp.replace("a=end-of-candidates", "a=candidate:9 1 udp 1 77.42.49.41 61000 typ relay raddr 127.0.0.1 rport 5\r\n"
                                     "a=end-of-candidates"))
    assert not [address for address in own if address in got]
    from aiortc.sdp import SessionDescription
    assert [m.host for m in SessionDescription.parse(got).media] == ["77.42.49.41"] * got.count("m=")


# ---- the call uses them

def session(turn):
    s = democall.DemoSession.__new__(democall.DemoSession)
    s.manager, s.account = types.SimpleNamespace(turn=turn), types.SimpleNamespace(ice_servers=lambda: pytest.fail("core was asked"))
    return s


def test_a_demos_call_never_asks_core_for_servers():
    assert session(types.SimpleNamespace(servers=lambda: ["the gate"]))._ice_servers() == ["the gate"]
    with pytest.raises(R.NoRoad):
        session(None)._ice_servers()
    with pytest.raises(R.NoRoad):
        session(None)._answer_out(answer(None))


def test_every_other_call_is_as_it_was():
    s = calls.CallSession.__new__(calls.CallSession)
    s.account = types.SimpleNamespace(ice_servers=lambda: ["core's"])
    assert s._ice_servers() == ["core's"] and s._answer_out("sdp") == "sdp"
