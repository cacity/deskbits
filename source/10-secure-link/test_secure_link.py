"""Real HTTPS integration tests; credentials live only in a temporary directory."""
import concurrent.futures
from email.message import Message
import hashlib
import json
from pathlib import Path
import ssl
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from secure_link import (Authenticator, Client, LinkError, LinkServer,
                         initialize, safe_filename, signed_headers, validate_upstream)


class Upstream(BaseHTTPRequestHandler):
    calls = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).calls.append((self.command, self.path, body))
        result = json.dumps({"path": self.path, "body": body.decode(),
                             "type": self.headers.get("Content-Type"),
                             "auth_leaked": bool(self.headers.get("X-Link-Signature"))}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(result)))
        self.end_headers()
        self.wfile.write(result)


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="secure-link-test-")
        cls.base = Path(cls.temp.name)
        cls.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        cls.ut = threading.Thread(target=cls.upstream.serve_forever, daemon=True)
        cls.ut.start()
        cls.sp, cls.cp = initialize(cls.base / "pairing", ["127.0.0.1"],
                                   upstream=f"http://127.0.0.1:{cls.upstream.server_port}",
                                   prefixes=["/jobs"])
        cls.server = LinkServer(cls.sp, bind=("127.0.0.1", 0))
        cls.st = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.st.start()
        config = json.loads(cls.cp.read_text())
        config["url"] = f"https://127.0.0.1:{cls.server.server_port}"
        cls.cp.write_text(json.dumps(config))
        cls.client = Client(cls.cp)

    @classmethod
    def tearDownClass(cls):
        for server in [cls.server, cls.upstream]:
            server.shutdown()
            server.server_close()
        cls.st.join(timeout=5)
        cls.ut.join(timeout=5)
        cls.temp.cleanup()

    def test_01_authenticated_ping(self):
        status, body = self.client.request("GET", "/v1/ping")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])

    def test_02_wrong_key_rejected(self):
        import base64
        cfg = {**self.client.config, "secret": base64.b64encode(b"x" * 32).decode()}
        hdr = signed_headers(cfg, "GET", "/v1/ping")
        self.assertEqual(self.client.request("GET", "/v1/ping", headers=hdr)[0], 401)

    def test_03_old_and_future_requests_rejected(self):
        for offset in [-120, 120]:
            hdr = signed_headers(self.client.config, "GET", "/v1/ping", stamp=int(time.time()) + offset)
            self.assertEqual(self.client.request("GET", "/v1/ping", headers=hdr)[0], 401)

    def test_04_modified_body_rejected(self):
        hdr = signed_headers(self.client.config, "PUT", "/v1/files/tampered.txt", b"original")
        self.assertEqual(self.client.request("PUT", "/v1/files/tampered.txt", b"modified", headers=hdr)[0], 401)
        self.assertFalse((self.server.files / "tampered.txt").exists())

    def test_05_modified_path_query_and_method_rejected(self):
        hdr = signed_headers(self.client.config, "GET", "/v1/ping?x=1")
        self.assertEqual(self.client.request("GET", "/v1/ping?x=2", headers=hdr)[0], 401)
        self.assertEqual(self.client.request("GET", "/v1/files", headers=hdr)[0], 401)
        hdr = signed_headers(self.client.config, "GET", "/v1/ping")
        self.assertEqual(self.client.request("POST", "/v1/ping", headers=hdr)[0], 401)

    def test_06_concurrent_replay_one_winner(self):
        hdr = signed_headers(self.client.config, "GET", "/v1/ping")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.client.request("GET", "/v1/ping", headers=hdr)[0], range(4)))
        self.assertEqual(sorted(results), [200, 409, 409, 409])

    def test_07_replay_database_survives_reinitialization(self):
        hdr = signed_headers(self.client.config, "GET", "/v1/ping")
        self.assertEqual(self.client.request("GET", "/v1/ping", headers=hdr)[0], 200)
        verifier = Authenticator(self.server.config, self.sp.parent / "replay.sqlite3")
        headers = Message()
        for k, v in hdr.items():
            headers[k] = v
        with self.assertRaises(LinkError) as exc:
            verifier.verify("GET", "/v1/ping", headers, b"")
        self.assertEqual(exc.exception.status, 409)

    def test_08_binary_and_unicode_filename_roundtrip(self):
        from urllib.parse import quote
        payload = bytes(range(256)) * 200 + "中文数据".encode()
        target = "/v1/files/" + quote("通信样本.bin", safe="")
        status, result = self.client.request("PUT", target, payload)
        self.assertEqual(status, 201)
        self.assertEqual(json.loads(result)["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(self.client.request("GET", target), (200, payload))
        files = json.loads(self.client.request("GET", "/v1/files")[1])["files"]
        self.assertIn("通信样本.bin", [f["name"] for f in files])

    def test_09_duplicate_upload_never_overwrites(self):
        target = "/v1/files/preserve.txt"
        self.assertEqual(self.client.request("PUT", target, b"one")[0], 201)
        self.assertEqual(self.client.request("PUT", target, b"two")[0], 409)
        self.assertEqual(self.client.request("GET", target)[1], b"one")

    def test_10_traversal_and_windows_special_names(self):
        for name in ["../x", "..%2Fx", "%2e%2e%5cx", "C%3Afoo", "CON.txt", "x.", "x%00z", "x%2Fy"]:
            with self.subTest(name=name):
                self.assertEqual(self.client.request("GET", "/v1/files/" + name)[0], 400)

    def test_11_signed_task_relay(self):
        target = "/v1/relay/jobs?mode=fast"
        status, data = self.client.request("POST", target, b'{"task":"demo"}', "application/json")
        self.assertEqual(status, 200)
        result = json.loads(data)
        self.assertEqual(result["path"], "/jobs?mode=fast")
        self.assertEqual(result["body"], '{"task":"demo"}')
        self.assertEqual(result["type"], "application/json")
        self.assertFalse(result["auth_leaked"])

    def test_12_task_allowlist_and_normalization(self):
        before = len(Upstream.calls)
        for path in ["/admin", "/jobsevil", "/jobs/../admin", "/jobs/%2e%2e/admin", "/jobs/%252e%252e/admin", "/jobs//admin"]:
            with self.subTest(path=path):
                self.assertIn(self.client.request("POST", "/v1/relay" + path, b"x")[0], [400, 403])
        self.assertEqual(len(Upstream.calls), before)

    def test_13_replayed_task_executed_once(self):
        target, payload = "/v1/relay/jobs", b"once"
        headers = signed_headers(self.client.config, "POST", target, payload)
        before = len(Upstream.calls)
        self.assertEqual(self.client.request("POST", target, payload, headers=headers)[0], 200)
        self.assertEqual(self.client.request("POST", target, payload, headers=headers)[0], 409)
        self.assertEqual(len(Upstream.calls), before + 1)

    def test_14_certificate_hostname_verification(self):
        import http.client
        ctx = ssl.create_default_context(cafile=str(self.cp.parent / "server.crt"))
        ctx.check_hostname = True
        import socket
        with socket.create_connection(("127.0.0.1", self.server.server_port)) as raw:
            with self.assertRaises(ssl.SSLCertVerificationError):
                ctx.wrap_socket(raw, server_hostname="wrong-host.invalid")

    def test_15_missing_authentication(self):
        self.assertEqual(self.client.request("GET", "/v1/ping", headers={"Content-Type": "application/octet-stream"})[0], 401)

    def test_16_client_does_not_trust_unrelated_certificate(self):
        import http.client
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.server_port, timeout=5,
                                           context=ssl.create_default_context())
        try:
            with self.assertRaises(ssl.SSLCertVerificationError):
                conn.request("GET", "/v1/ping")
        finally:
            conn.close()

    def test_17_local_upstream_only(self):
        for url in ["http://example.com:8000", "http://127.0.0.1.evil.test", "http://user:pass@127.0.0.1", "http://127.0.0.1/admin", "https://127.0.0.1", "http://127.0.0.1?x=1"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_upstream(url)

    def test_18_oversized_content_length_rejected_before_read(self):
        import http.client
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.server_port,
                                           context=self.client.context, timeout=5)
        try:
            conn.putrequest("PUT", "/v1/files/huge.bin")
            conn.putheader("Content-Length", str(65 * 1024 * 1024))
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 413)
        finally:
            conn.close()

    def test_19_duplicate_signed_headers_rejected(self):
        import http.client
        hdr = signed_headers(self.client.config, "GET", "/v1/ping")
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.server_port,
                                           context=self.client.context, timeout=5)
        try:
            conn.putrequest("GET", "/v1/ping")
            for k, v in hdr.items():
                conn.putheader(k, v)
            conn.putheader("X-Link-Time", hdr["X-Link-Time"])
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 401)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
