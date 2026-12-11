"""
Offline tests for the self-contained gateway package. No network, no Exness account.

    python -m unittest discover -s modules/exness-api/tests

* Signing is checked against the test vector Exness publishes (RFC 8032 test key).
* The REST client runs against a fake Access Point that VERIFIES every signature
  with the public key, so a signed path that differs from the sent one fails here.
* The streams run against a fake WebSocket server.
"""
import asyncio
import base64
import json
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: E402

import exness_trader_api as X  # noqa: E402
from exness_trader_api import errors as E, hmr, mcp  # noqa: E402
from exness_trader_api.signing import body_hash  # noqa: E402

VECTOR_KEY = ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
              "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
VECTOR_PEM = ("-----BEGIN PRIVATE KEY-----\n"
              "MC4CAQAwBQYDK2VwBCIEIJ1hsZ3v/VpguoRK9JLsLMREScVpezJpGXA7rAMcrn9g\n"
              "-----END PRIVATE KEY-----")
VECTOR_DATA = ("eyJhcGlfa2V5IjoiZXhuc2stc3ludGhldGljLWV4YW1wbGUiLCJpZGVtcG90ZW5jeV9rZXkiOiIiLCJ0aW1"
               "lc3RhbXAiOjE3NzM2NTYwNzAxMjMsInNpZ25fdmVyc2lvbiI6MSwibWV0aG9kIjoiR0VUIiwicGF0aCI6Ii9"
               "2MS90cmFkaW5nL2FjY2Vzcy1wb2ludD9hY2NvdW50X2lkPTEyMzQ1NiIsImJvZHlfaGFzaCI6IjQ3REVRcG"
               "o4SEJTYS1fVEltVy01SkNldVFlUmttNU5NcEpXWkczaFN1RlUifQ")
VECTOR_SIGN = "l-H_Acia8YoTjKFMg-3fon3NOEX8TalNVA7c01DQ9dHb7pVBJC4y06qC-DbpETzh1KToiOprqEV6uzN3t69ICQ"
PUB = Ed25519PublicKey.from_public_bytes(bytes.fromhex(VECTOR_KEY[64:]))


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Signing(unittest.TestCase):
    def test_vector_hex(self):
        h = X.Signer("exnsk-synthetic-example", VECTOR_KEY).headers(
            "GET", "/v1/trading/access-point?account_id=123456", timestamp_ms=1773656070123)
        self.assertEqual(h["EXN-DATA"], VECTOR_DATA)
        self.assertEqual(h["EXN-SIGN"], VECTOR_SIGN)
        self.assertEqual(h["EXN-IDEMPOTENCY-KEY"], "")
        self.assertEqual(h["EXN-TIMESTAMP"], "1773656070123")
        self.assertEqual(h["EXN-SIGN-VERSION"], "1")

    def test_vector_pem_and_flattened_pem(self):
        for pem in (VECTOR_PEM, VECTOR_PEM.replace("\n", " "), VECTOR_PEM.replace("\n", "")):
            h = X.Signer("exnsk-synthetic-example", pem).headers(
                "GET", "/v1/trading/access-point?account_id=123456", timestamp_ms=1773656070123)
            self.assertEqual(h["EXN-SIGN"], VECTOR_SIGN)

    def test_mangled_key_refused(self):
        bad = VECTOR_KEY[:-2] + "00"
        with self.assertRaises(X.signing.KeyFormatError):
            X.load_signing_key(bad)
        with self.assertRaises(X.signing.KeyFormatError):
            X.load_signing_key("not a key")

    def test_empty_body_hash(self):
        self.assertEqual(body_hash(b""), "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU")


class Decimals(unittest.TestCase):
    def test_volume_grid(self):
        self.assertEqual(X.fmt_volume(0.013, "0.01", "0.01", "200"), "0.01")
        self.assertEqual(X.fmt_volume(1.239, "0.01", "0.01", "200"), "1.23")
        self.assertEqual(X.fmt_volume(500, "0.01", "0.01", "200"), "200")
        with self.assertRaises(ValueError):
            X.fmt_volume(0.001, "0.01", "0.01", "200")

    def test_price(self):
        self.assertEqual(X.fmt_price(1.234567, 5), "1.23457")
        self.assertEqual(X.fmt_price(2310.5, 2), "2310.5")
        self.assertEqual(X.fmt_price(0.00001, 5), "0.00001")    # never 1e-05


# ── a fake Access Point that checks signatures ─────────────────────────────────
class Fake:
    state = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _verify(self, body: bytes):
        data = self.headers.get("EXN-DATA")
        sig = self.headers.get("EXN-SIGN")
        raw = unb64(data)
        PUB.verify(unb64(sig), raw)                      # raises on a bad signature
        payload = json.loads(raw)
        assert payload["path"] == self.path, (payload["path"], self.path)
        assert payload["method"] == self.command
        assert payload["body_hash"] == body_hash(body)
        assert payload["idempotency_key"] == self.headers.get("EXN-IDEMPOTENCY-KEY", "")
        return payload

    def _reply(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _route(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        try:
            p = self._verify(body)
        except Exception as e:
            Fake.state.setdefault("bad", []).append(str(e))
            return self._reply(401, {"code": 1001, "error_message": "AUTH_INVALID_SIGNATURE"})
        Fake.state.setdefault("calls", []).append((self.command, self.path, p["idempotency_key"]))
        path = self.path.split("?")[0]
        a = "/v1/configuration/accounts/123456"
        if path == "/v1/trading/access-point":
            return self._reply(200, {"access_point": Fake.state["ap"], "account_id": "123456"})
        if path == a + "/limits":
            return self._reply(200, {"limits": {"rest": {
                "global_account_rate": {"limit": 50, "window_seconds": 1},
                "methods": [{"api_operation_id": "getCandleHistory", "http_method": "GET",
                             "path": "x", "rate_limit": {"limit": 10, "window_seconds": 1},
                             "limits": {"max_candles_per_request": 3}}]},
                "websocket": {}}})
        if path == a + "/account":
            return self._reply(200, {"account_id": "123456", "create_date": "2026-01-01T00:00:00+00:00",
                                     "settings": {"currency": "USD", "leverage": "1:2000",
                                                  "trade_mode": "enabled", "account_status": "active",
                                                  "execution_mode": "market"}})
        if path == "/v1/market-data/accounts/123456/candles":
            Fake.state["candle_q"] = self.path
            # three candles a minute apart, ending before `from`
            from urllib.parse import parse_qs, urlsplit
            q = parse_qs(urlsplit(self.path).query)
            frm = datetime.fromisoformat(q["from"][0]).timestamp()
            cnt = int(q["count"][0])
            out = []
            for i in range(abs(cnt), 0, -1):
                t = frm - 60 * i
                if t < Fake.state.get("floor", 0):
                    continue
                out.append({"time": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                            "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10})
            return self._reply(200, {"candles": out})
        if path == "/v1/trading/accounts/123456/positions" and self.command == "POST":
            if Fake.state.get("drop_first_write") and not Fake.state.get("dropped"):
                Fake.state["dropped"] = True
                self.connection.close()                 # the connection dies mid-write
                return
            return self._reply(202, {"operation_id": "77", "client_request_id": p["idempotency_key"],
                                     "status": "accepted"})
        if path == "/v1/trading/accounts/123456/operations/77":
            Fake.state["polls"] = Fake.state.get("polls", 0) + 1
            st = "pending" if Fake.state["polls"] < 2 else Fake.state.get("final", "confirmed")
            return self._reply(200, {"operation_id": "77", "status": st,
                                     "error_code": 5006 if st == "rejected" else None,
                                     "error_message": "TRADING_RULE_INSUFFICIENT_MARGIN" if st == "rejected" else None,
                                     "created_at": "x", "updated_at": "x"})
        return self._reply(404, {"code": 2000, "error_message": "ACCOUNT_NOT_FOUND"})

    do_GET = do_POST = do_DELETE = do_PATCH = _route


class FakeTLSClient(X.TraderClient):
    """The real client, aimed at http:// for the test server (production is https only)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)

    def discover(self, force=False):
        if self.access_point and not force:
            return self.access_point
        data = self._send(self.gateway, "GET", "/v1/trading/access-point",
                          [("account_id", self.account_id)])
        self.access_point = data["access_point"]
        return self.access_point


class Rest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.state = {"ap": self.url}

    def client(self):
        c = FakeTLSClient("exnsk-synthetic-example", VECTOR_KEY, "https://gateway.example", "123456")
        c.gateway = self.url
        return c

    def test_signed_reads_verify_and_discovery_once(self):
        c = self.client()
        acc = c.account()
        self.assertEqual(acc["settings"]["currency"], "USD")
        c.account()
        disc = [x for x in Fake.state["calls"] if x[1].startswith("/v1/trading/access-point")]
        self.assertEqual(len(disc), 1)
        self.assertFalse(Fake.state.get("bad"), Fake.state.get("bad"))
        self.assertEqual(X.parse_leverage(acc["settings"]["leverage"]), 2000)

    def test_query_signed_exactly_as_sent(self):
        c = self.client()
        c.candles("EURUSD", "M1", frm=datetime(2026, 3, 16, 12, 54, 30, tzinfo=timezone.utc), count=-2)
        self.assertIn("from=2026-03-16T12%3A54%3A30%2B00%3A00", Fake.state["candle_q"])
        self.assertFalse(Fake.state.get("bad"), Fake.state.get("bad"))

    def test_candles_back_pages_past_cap(self):
        c = self.client()
        Fake.state["floor"] = time.time() - 60 * 7.5
        rows = c.candles_back("EURUSD", "M1", 10)
        times = [X.epoch(r["time"]) for r in rows]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), len(set(times)))
        self.assertEqual(len(rows), 7)                    # all there is above the floor

    def test_write_then_wait_confirmed(self):
        c = self.client()
        ack = c.open_position("EURUSD", "buy", "0.01", stop_loss=1.05)
        self.assertEqual(ack["operation_id"], "77")
        self.assertTrue(X.signing.IDEMPOTENCY_KEY.match(ack["idempotency_key"]))
        res = c.wait(ack, timeout=10)
        self.assertTrue(res["ok"])

    def test_write_rejected_explained(self):
        Fake.state["final"] = "rejected"
        c = self.client()
        with self.assertRaises(X.TradeRejected) as cm:
            c.wait(c.open_position("EURUSD", "buy", "0.01"), timeout=10)
        self.assertIn("free margin", str(cm.exception))

    def test_dropped_write_retried_with_same_key(self):
        Fake.state["drop_first_write"] = True
        c = self.client()
        ack = c.open_position("EURUSD", "buy", "0.01")
        posts = [x for x in Fake.state["calls"] if x[0] == "POST"]
        self.assertEqual(len(posts), 2)                   # the dropped one, then the retry
        self.assertEqual({p[2] for p in posts}, {ack["idempotency_key"]})   # same key both times

    def test_errors_classified(self):
        self.assertIsInstance(E.from_response(403, "<html>blocked</html>"), E.Blocked)
        self.assertIsInstance(E.from_response(403, {"code": 1002}), E.PermissionDenied)
        self.assertIsInstance(E.from_response(429, {"code": 3015}), E.RateLimited)
        self.assertIsInstance(E.from_response(503, {"code": 2}), E.Unavailable)
        self.assertIn("close-only", E.explain(2002))


# ── the gateway is found, never asked for ──────────────────────────────────────
class NotTheApi(BaseHTTPRequestHandler):
    """A host in the way: a Cloudflare-style HTML 403, or the API's own JSON 401."""
    mode = "html403"
    hits = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        NotTheApi.hits += 1
        if NotTheApi.mode == "json401":
            raw, ctype, code = json.dumps({"code": 1000, "error_message": "AUTH_INVALID_API_KEY"}).encode(), "application/json", 401
        else:
            raw, ctype, code = b"<html>Attention Required</html>", "text/html", 403
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Gateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.api = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.api_url = f"http://127.0.0.1:{cls.api.server_address[1]}"
        cls.wall = ThreadingHTTPServer(("127.0.0.1", 0), NotTheApi)
        cls.wall_url = f"http://127.0.0.1:{cls.wall.server_address[1]}"
        for s in (cls.api, cls.wall):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.dead_url = f"http://127.0.0.1:{s.getsockname()[1]}"   # nothing listens here
        s.close()

    @classmethod
    def tearDownClass(cls):
        cls.api.shutdown()
        cls.wall.shutdown()

    def setUp(self):
        Fake.state = {"ap": self.api_url}
        NotTheApi.mode, NotTheApi.hits = "html403", 0

    def client(self, hosts):
        c = X.TraderClient("exnsk-synthetic-example", VECTOR_KEY, None, "123456", timeout=3)
        c.gateways, c.gateway = list(hosts), hosts[0]      # http:// for the test only
        return c

    def test_none_means_the_published_hosts(self):
        c = X.TraderClient("exnsk-synthetic-example", VECTOR_KEY, None, "123456")
        self.assertEqual(c.gateways, list(X.GATEWAYS))
        c = X.TraderClient("exnsk-synthetic-example", VECTOR_KEY, "https://api.exness.com/", "123456")
        self.assertEqual(c.gateways[0], "https://api.exness.com")
        self.assertEqual(sorted(c.gateways), sorted(X.GATEWAYS))   # no duplicate

    def test_unreachable_and_blocked_hosts_passed_over(self):
        c = self.client([self.dead_url, self.wall_url, self.api_url])
        data = c._discover_any()
        self.assertEqual(data["access_point"], self.api_url)
        self.assertEqual(c.gateway, self.api_url)                  # remembered
        self.assertEqual(NotTheApi.hits, 1)
        c._discover_any()
        self.assertEqual(NotTheApi.hits, 1)                        # asked first next time

    def test_an_answer_from_the_api_ends_the_search(self):
        NotTheApi.mode = "json401"
        c = self.client([self.wall_url, self.api_url])
        with self.assertRaises(E.AuthError):
            c._discover_any()
        self.assertFalse(Fake.state.get("calls"))                  # the second never asked

    def test_none_answering_names_every_host(self):
        c = self.client([self.dead_url, self.wall_url])
        with self.assertRaises(E.Blocked) as cm:
            c._discover_any()
        self.assertIn("No Exness gateway answered", str(cm.exception))
        self.assertIn("127.0.0.1", str(cm.exception))


# ── streams against a fake WebSocket server ────────────────────────────────────
class Streams(unittest.TestCase):
    def test_events_snapshot_transactions_and_ticks(self):
        from websockets.asyncio.server import serve

        got = {"subs": []}

        async def handler(ws):
            headers = ws.request.headers
            raw = unb64(headers["EXN-DATA"])
            PUB.verify(unb64(headers["EXN-SIGN"]), raw)
            path = json.loads(raw)["path"]
            got.setdefault("paths", []).append(path)
            async for m in ws:
                msg = json.loads(m)
                got["subs"].append(msg)
                ev = msg["subscribe"]["event"]
                if ev == "transactions":
                    await ws.send(json.dumps({"event_type": "trading_state_snapshot", "payload": {
                        "orders": [], "positions": [{"position_id": "1", "direction": "buy",
                                                     "instrument": "EURUSD", "volume": "0.1",
                                                     "state": "open", "create_time": "x"}],
                        "account_state": {"balance": "100.00", "equity": "101.00",
                                          "used_margin": "5.00"}}}))
                    await asyncio.sleep(0.1)
                    await ws.send(json.dumps({"event_type": "transaction_event", "status": "success",
                                              "client_request_id": "open-abc", "operation_id": "9",
                                              "payload": {"positions": [{"position_id": "2",
                                                                         "direction": "sell", "instrument": "XAUUSD",
                                                                         "volume": "0.01", "state": "open",
                                                                         "create_time": "x"}]}}))
                if ev == "ticks":
                    for name in msg["subscribe"]["instruments"]:
                        await ws.send(json.dumps({"instrument": name, "bid": 1.1, "ask": 1.2,
                                                  "timestamp": "2026-12-11T00:00:00+00:00"}))

        loop = asyncio.new_event_loop()
        started = threading.Event()
        port = {}

        async def main():
            async with serve(handler, "127.0.0.1", 0, subprotocols=[X.stream.SUBPROTOCOL]) as server:
                port["p"] = server.sockets[0].getsockname()[1]
                started.set()
                await asyncio.Future()

        threading.Thread(target=lambda: loop.run_until_complete(main()), daemon=True).start()
        started.wait(5)

        c = X.TraderClient("exnsk-synthetic-example", VECTOR_KEY, "https://gw.example", "123456",
                           access_point="https://127.0.0.1", meter=False)

        # Point the streams at ws:// for the test (production is wss:// only).
        async def connect(self):
            from websockets.asyncio.client import connect as cx
            headers = self.client.signer.headers("GET", self.path)
            return await cx(f"ws://127.0.0.1:{port['p']}{self.path}", additional_headers=headers,
                            subprotocols=[X.stream.SUBPROTOCOL])
        orig = X.stream._Stream._connect
        X.stream._Stream._connect = connect
        try:
            ev = X.EventsStream(c, account_state=False).start()
            tk = X.TicksStream(c, at_stake=ev.at_stake).start()
            deadline = time.time() + 5
            while not ev.authoritative and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(ev.authoritative)
            res = ev.result_for("open-abc", None, wait=3)
            self.assertEqual(res["operation_id"], "9")
            st = ev.state()
            self.assertEqual(sorted(p["position_id"] for p in st["positions"]), ["1", "2"])
            self.assertEqual(st["account_state"]["equity"], "101.00")
            self.assertTrue(ev.at_stake())
            t = tk.get("EURUSD", wait=3)
            self.assertEqual((t["bid"], t["ask"]), (1.1, 1.2))
            self.assertIn("/v1/server-events/accounts/123456/ws/events", got["paths"])
            self.assertIn("/v1/server-events/accounts/123456/ws/ticks", got["paths"])
            ev.stop()
            tk.stop()
        finally:
            X.stream._Stream._connect = orig

    def test_pacing(self):
        p = X.Pacing()
        self.assertEqual([p.delay(n) for n in range(1, 8)], [5, 10, 20, 40, 80, 120, 120])
        self.assertEqual(p.delay(6, stake=True), 10)


class Hmr(unittest.TestCase):
    def test_regular_and_weekly(self):
        now = datetime(2026, 12, 11, 13, 30, tzinfo=timezone.utc)      # a Friday
        reg = {"period_id": "1", "event_type": "regular", "instruments": ["XAUUSD"],
               "leverage": "200", "start_time": "2026-12-11 13:25:00", "end_time": "2026-12-11 13:45:00"}
        wk = {"period_id": "2", "event_type": "periodic", "instruments": ["EURUSD"],
              "leverage": "1:100", "start_time": "Fri, 20:55:00", "end_time": "Mon, 00:05:00"}
        self.assertEqual(hmr.cap([reg, wk], "XAUUSD", now), 200)
        self.assertIsNone(hmr.cap([reg, wk], "EURUSD", now))
        s, e = hmr.window(wk, now)
        self.assertEqual(datetime.fromtimestamp(s, timezone.utc).strftime("%a %H:%M"), "Fri 20:55")
        self.assertEqual(datetime.fromtimestamp(e, timezone.utc).strftime("%a %H:%M"), "Mon 00:05")
        later = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)      # Saturday
        self.assertEqual(hmr.cap([wk], "EURUSD", later), 100)


class Mcp(unittest.TestCase):
    def test_find_accounts_any_shape(self):
        data = {"accounts": [{"account_id": "123456789", "currency": "USD", "type": "Standard",
                              "platform": "mt5", "server": "Exness-MT5Real8", "is_demo": False},
                             {"login": 98765432, "currency": "USC", "account_type": "demo"}],
                "partner": {"id": 5}}
        acc = mcp.find_accounts(data)
        self.assertEqual([a["account_id"] for a in acc], ["123456789", "98765432"])
        self.assertTrue(acc[0]["is_real"])
        self.assertFalse(acc[1]["is_real"])

    def test_accounts_tool_picked(self):
        tools = [{"name": "search_docs", "inputSchema": {"required": ["q"]}},
                 {"name": "get_partner_clients"},
                 {"name": "get_trading_account", "inputSchema": {"required": ["account_id"]}},
                 {"name": "list_trading_accounts", "inputSchema": {"type": "object"}}]
        self.assertEqual(mcp.accounts_tool(tools), "list_trading_accounts")


if __name__ == "__main__":
    unittest.main()
