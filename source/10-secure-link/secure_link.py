"""HTTPS + per-request HMAC authentication for two paired computers.

This protocol is application-specific; it is not an RFC 9421 implementation.
Only the initializer needs cryptography. Networking uses Python's standard library.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

VERSION = "0.1.0"
MAX_BODY = 64 * 1024 * 1024
WINDOW = 60
IDENT = re.compile(r"^[a-f0-9]{32}$")
DIGEST = re.compile(r"^[a-f0-9]{64}$")
RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)", re.I)


class LinkError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message
        super().__init__(message)


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def private_directory(path):
    """Restrict newly created credential directories to this account and SYSTEM."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=False, mode=0o700)
    if os.name == "nt":
        result = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True, text=True, check=True,
        )
        import csv
        sid = next(csv.reader([result.stdout.strip()]))[1]
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r",
             f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
            capture_output=True, check=True,
        )
    return path


def initialize(directory, hosts, port=8843, upstream=None, prefixes=()):
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

    if not hosts or not 1 <= port <= 65535:
        raise ValueError("Supply a server IP/hostname and a valid port")
    if upstream:
        validate_upstream(upstream)
    for prefix in prefixes:
        if not prefix.startswith("/") or "?" in prefix or "#" in prefix:
            raise ValueError("Allowed API prefixes must be absolute URL paths")
    root = private_directory(Path(directory).resolve())
    server = private_directory(root / "server")
    client = private_directory(root / "client")
    key = ec.generate_private_key(ec.SECP256R1())
    san = []
    for host in dict.fromkeys(hosts + ["localhost", "127.0.0.1"]):
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            san.append(x509.DNSName(host))
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Secure LAN Link")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_bytes = cert.public_bytes(serialization.Encoding.PEM)
    (server / "server.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    (server / "server.crt").write_bytes(cert_bytes)
    (client / "server.crt").write_bytes(cert_bytes)
    secret = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    server_id, client_id = secrets.token_hex(16), secrets.token_hex(16)
    cfg = {
        "version": 1, "server_id": server_id, "listen": "0.0.0.0", "port": port,
        "certificate": "server.crt", "private_key": "server.key",
        "clients": {client_id: secret}, "shared_directory": "files",
        "replay_database": "replay.sqlite3", "max_body_bytes": MAX_BODY,
        "time_window_seconds": WINDOW, "upstream": upstream,
        "allowed_api_prefixes": list(prefixes),
    }
    hostname = f"[{hosts[0]}]" if ":" in hosts[0] else hosts[0]
    ccfg = {
        "version": 1, "server_id": server_id, "client_id": client_id, "secret": secret,
        "url": f"https://{hostname}:{port}", "certificate": "server.crt",
        "max_body_bytes": MAX_BODY,
    }
    for path, content in [(server / "server.json", cfg), (client / "client.json", ccfg)]:
        path.write_text(json.dumps(content, indent=2), encoding="utf-8")
        if os.name != "nt":
            path.chmod(0o600)
    if os.name != "nt":
        (server / "server.key").chmod(0o600)
    (server / "files").mkdir(mode=0o700)
    return server / "server.json", client / "client.json"


def canonical(server_id, client_id, method, target, content_type, stamp, nonce, digest):
    parts = ["LANLINK1", server_id, client_id, method, target,
             content_type, stamp, nonce, digest]
    if any("\n" in x or "\r" in x for x in parts):
        raise ValueError("Invalid signature component")
    return "\n".join(parts).encode("utf-8")


def signature(secret, **parts):
    return hmac.new(base64.b64decode(secret, validate=True), canonical(**parts),
                    hashlib.sha256).hexdigest()


def signed_headers(config, method, target, body=b"", content_type="application/octet-stream",
                   stamp=None, nonce=None):
    parts = dict(
        server_id=config["server_id"], client_id=config["client_id"],
        method=method, target=target, content_type=content_type,
        stamp=str(int(time.time()) if stamp is None else stamp),
        nonce=nonce or secrets.token_hex(16), digest=hashlib.sha256(body).hexdigest(),
    )
    return {
        "Content-Type": content_type,
        "X-Link-Server": parts["server_id"], "X-Link-Client": parts["client_id"],
        "X-Link-Time": parts["stamp"], "X-Link-Nonce": parts["nonce"],
        "X-Link-Digest": parts["digest"],
        "X-Link-Signature": signature(config["secret"], **parts),
    }


class Authenticator:
    def __init__(self, config, database):
        self.config, self.database = config, str(database)
        with sqlite3.connect(self.database) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS nonces "
                       "(client TEXT, nonce TEXT, expires INTEGER, PRIMARY KEY(client,nonce))")
            db.execute("CREATE INDEX IF NOT EXISTS nonce_expiry ON nonces(expires)")

    def verify(self, method, target, headers, body, now=None):
        now = int(time.time()) if now is None else now
        def one(name):
            values = headers.get_all(name, [])
            if len(values) != 1:
                raise LinkError(401, "Authentication required")
            return values[0]
        server_id, client_id = one("X-Link-Server"), one("X-Link-Client")
        stamp, nonce = one("X-Link-Time"), one("X-Link-Nonce")
        digest, supplied = one("X-Link-Digest"), one("X-Link-Signature")
        content_type = one("Content-Type")
        secret = self.config["clients"].get(client_id)
        if (server_id != self.config["server_id"] or not secret or
                not IDENT.fullmatch(nonce) or not DIGEST.fullmatch(digest) or
                not DIGEST.fullmatch(supplied) or not re.fullmatch(r"[0-9]{1,12}", stamp)):
            raise LinkError(401, "Invalid authentication")
        window = self.config.get("time_window_seconds", WINDOW)
        if abs(now - int(stamp)) > window:
            raise LinkError(401, "Request expired or clocks out of sync")
        expected = signature(secret, server_id=server_id, client_id=client_id,
                             method=method, target=target, content_type=content_type,
                             stamp=stamp, nonce=nonce, digest=digest)
        if not hmac.compare_digest(expected, supplied):
            raise LinkError(401, "Invalid signature")
        if not hmac.compare_digest(hashlib.sha256(body).hexdigest(), digest):
            raise LinkError(401, "Body digest mismatch")
        # UNIQUE + transaction make simultaneous duplicates fail, including after restart.
        try:
            with sqlite3.connect(self.database, timeout=10) as db:
                db.execute("DELETE FROM nonces WHERE expires < ?", (now,))
                db.execute("INSERT INTO nonces VALUES (?,?,?)",
                           (client_id, nonce, int(stamp) + window + 2))
        except sqlite3.IntegrityError:
            raise LinkError(409, "Request already used") from None


def validate_upstream(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.username or parsed.password or
            parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or
            parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Upstream must be a local HTTP service, e.g. http://127.0.0.1:8000")
    return parsed


def safe_filename(raw):
    try:
        name = unquote(raw, errors="strict")
    except UnicodeError:
        raise LinkError(400, "Invalid filename") from None
    if (not name or len(name) > 180 or name in {".", ".."} or
            any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name) or
            name.endswith((".", " ")) or RESERVED.match(name)):
        raise LinkError(400, "Use a plain filename without folders")
    return name


class LinkServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, config_path, *, bind=None):
        self.config_path = Path(config_path).resolve()
        self.config = load_json(config_path)
        base = self.config_path.parent
        self.files = (base / self.config["shared_directory"]).resolve()
        self.files.mkdir(parents=True, exist_ok=True)
        self.file_lock = threading.Lock()
        self.auth = Authenticator(self.config, base / self.config["replay_database"])
        self.slots = threading.BoundedSemaphore(16)
        if self.config.get("upstream"):
            validate_upstream(self.config["upstream"])
        address = bind or (self.config["listen"], self.config["port"])
        if ":" in address[0]:
            import socket
            self.address_family = socket.AF_INET6
        super().__init__(address, LinkHandler)
        try:
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.minimum_version = ssl.TLSVersion.TLSv1_2
            tls.load_cert_chain(base / self.config["certificate"], base / self.config["private_key"])
            self.socket = tls.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)
        except BaseException:
            self.server_close()
            raise

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(20)
        return sock, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class LinkHandler(BaseHTTPRequestHandler):
    server_version = "SecureLink/" + VERSION
    sys_version = ""

    def log_message(self, *args):
        pass  # No URLs, task bodies, credentials or client headers in logs.

    def handle(self):
        try:
            super().handle()
        except (OSError, ssl.SSLError):
            # Includes rejected TLS certificates and clients that disconnect early.
            self.close_connection = True

    def reply(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        try:
            if (len(self.path) > 8192 or not self.path.startswith("/") or
                    self.path.startswith("//") or "#" in self.path):
                raise LinkError(400, "Invalid request target")
            if self.headers.get("Transfer-Encoding"):
                raise LinkError(400, "Chunked requests are not supported")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]+", lengths[0])):
                raise LinkError(400, "Invalid content length")
            length = int(lengths[0]) if lengths else 0
            if length > self.server.config.get("max_body_bytes", MAX_BODY):
                raise LinkError(413, "Request exceeds configured size limit")
            # Fast rejection before buffering unauthenticated uploads.
            if not self.headers.get("X-Link-Signature"):
                raise LinkError(401, "Authentication required")
            body = self.rfile.read(length)
            if len(body) != length:
                raise LinkError(400, "Incomplete request body")
            self.server.auth.verify(self.command, self.path, self.headers, body)
            self.route(body)
        except LinkError as exc:
            self.reply(exc.status, {"error": exc.message})
        except (TimeoutError, ConnectionError, ssl.SSLError):
            self.close_connection = True
        except Exception:
            self.reply(500, {"error": "Local operation failed; check configuration and file permissions"})

    def route(self, body):
        parsed = urlsplit(self.path)
        if parsed.path == "/v1/ping" and self.command == "GET":
            return self.reply(200, {"ok": True, "version": VERSION, "time": int(time.time())})
        if parsed.path == "/v1/files" and self.command == "GET":
            with self.server.file_lock:
                files = [{"name": p.name, "bytes": p.stat().st_size}
                         for p in self.server.files.iterdir()
                         if p.is_file() and not p.is_symlink() and not p.name.startswith(".upload-")]
            return self.reply(200, {"files": sorted(files, key=lambda x: x["name"])})
        if parsed.path.startswith("/v1/files/"):
            name = safe_filename(parsed.path[len("/v1/files/"):])
            path = self.server.files / name
            with self.server.file_lock:
                if path.is_symlink() or path.resolve().parent != self.server.files:
                    raise LinkError(403, "Path is not an ordinary shared file")
                if self.command == "PUT":
                    if path.exists():
                        raise LinkError(409, "Filename already exists; choose another name")
                    fd, temp = tempfile.mkstemp(prefix=".upload-", dir=self.server.files)
                    try:
                        with os.fdopen(fd, "wb") as f:
                            f.write(body)
                            f.flush()
                            os.fsync(f.fileno())
                        try:
                            os.link(temp, path)  # Atomic create, never overwrite a concurrent file.
                        except FileExistsError:
                            raise LinkError(409, "Filename already exists") from None
                    finally:
                        os.unlink(temp)
                    return self.reply(201, {"name": name, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()})
                if self.command == "GET":
                    if not path.is_file():
                        raise LinkError(404, "File not found")
                    with path.open("rb") as f:
                        data = f.read(self.server.config.get("max_body_bytes", MAX_BODY) + 1)
                    if len(data) > self.server.config.get("max_body_bytes", MAX_BODY):
                        raise LinkError(413, "File exceeds configured size limit")
                    return self.reply(200, data, "application/octet-stream")
        if parsed.path.startswith("/v1/relay/"):
            return self.relay(body)
        raise LinkError(404, "Endpoint not found")

    def relay(self, body):
        url = self.server.config.get("upstream")
        if not url:
            raise LinkError(403, "Task relay is not configured")
        target = self.path[len("/v1/relay"):]
        plain = unquote(urlsplit(target).path, errors="strict")
        # Prevent path normalization from bypassing a prefix restriction.
        if ("\\" in plain or "%" in plain or "//" in plain or any(ord(c) < 32 for c in plain) or
                any(x in {".", ".."} for x in plain.split("/")[1:])):
            raise LinkError(400, "Use a canonical API path without traversal or empty segments")
        prefixes = self.server.config.get("allowed_api_prefixes", [])
        if not any(plain == p.rstrip("/") or plain.startswith(p.rstrip("/") + "/") for p in prefixes):
            raise LinkError(403, "API path is not allowed")
        upstream = validate_upstream(url)
        # Resolve localhost to a fixed loopback literal; no environment proxies or redirects.
        host = "::1" if upstream.hostname == "::1" else "127.0.0.1"
        conn = http.client.HTTPConnection(host, upstream.port or 80, timeout=120)
        try:
            conn.request(self.command, target, body, {"Content-Type": self.headers["Content-Type"]})
            response = conn.getresponse()
            data = response.read(self.server.config.get("max_body_bytes", MAX_BODY) + 1)
            if len(data) > self.server.config.get("max_body_bytes", MAX_BODY):
                raise LinkError(502, "Upstream response exceeds configured size limit")
            if 300 <= response.status < 400:
                raise LinkError(502, "Upstream redirects are not forwarded")
            self.reply(response.status, data, response.getheader("Content-Type", "application/octet-stream"))
        except (OSError, http.client.HTTPException):
            raise LinkError(502, "Task service did not return a complete response; query its task status before retrying") from None
        finally:
            conn.close()

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = dispatch


class Client:
    def __init__(self, config_path):
        path = Path(config_path).resolve()
        self.config = load_json(path)
        self.url = urlsplit(self.config["url"])
        if (self.url.scheme != "https" or self.url.username or self.url.password or
                self.url.path not in {"", "/"} or self.url.query or self.url.fragment):
            raise ValueError("Client URL must be an HTTPS origin")
        self.context = ssl.create_default_context(cafile=str(path.parent / self.config["certificate"]))
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2

    def request(self, method, target, body=b"", content_type="application/octet-stream", *, headers=None):
        if not target.startswith("/") or target.startswith("//") or "#" in target:
            raise ValueError("Use an absolute URL path, not a full URL")
        if len(body) > self.config.get("max_body_bytes", MAX_BODY):
            raise ValueError("Request exceeds configured size limit")
        hdr = headers or signed_headers(self.config, method, target, body, content_type)
        # http.client deliberately bypasses HTTP_PROXY/HTTPS_PROXY for LAN traffic.
        conn = http.client.HTTPSConnection(self.url.hostname, self.url.port or 443,
                                           context=self.context, timeout=140)
        try:
            conn.request(method, target, body, hdr)
            r = conn.getresponse()
            data = r.read(self.config.get("max_body_bytes", MAX_BODY) + 1)
            if len(data) > self.config.get("max_body_bytes", MAX_BODY):
                raise ValueError("Response exceeds configured size limit")
            return r.status, data
        finally:
            conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Secure LAN Link " + VERSION)
    subs = parser.add_subparsers(dest="command", required=True)
    init = subs.add_parser("init", help="Create a new offline pairing on the server computer")
    init.add_argument("--directory", required=True)
    init.add_argument("--host", action="append", required=True, help="Server IP or hostname; repeat for additional names")
    init.add_argument("--port", type=int, default=8843)
    init.add_argument("--upstream", help="Existing task service, e.g. http://127.0.0.1:8000")
    init.add_argument("--allow-prefix", action="append", default=[])
    serve = subs.add_parser("serve", help="Start the HTTPS server")
    serve.add_argument("--config", required=True)
    for command in ["ping", "list", "upload", "download", "request"]:
        p = subs.add_parser(command)
        p.add_argument("--config", required=True)
        if command == "upload":
            p.add_argument("file")
            p.add_argument("--name")
        if command == "download":
            p.add_argument("name")
            p.add_argument("--out", required=True)
        if command == "request":
            p.add_argument("method", choices=["GET", "POST", "PUT", "PATCH", "DELETE"])
            p.add_argument("path", help="Existing API path, e.g. /jobs")
            p.add_argument("--body-file")
            p.add_argument("--content-type", default="application/json")
    args = parser.parse_args(argv)
    if args.command == "init":
        server, client = initialize(args.directory, args.host, args.port, args.upstream, args.allow_prefix)
        print(f"Server config: {server}\nClient pairing folder: {client.parent}")
        print("Keep both folders private. Copy only client/ to the controlling computer via a trusted channel.")
        return 0
    if args.command == "serve":
        server = LinkServer(args.config)
        print(f"Secure Link listening on HTTPS port {server.server_address[1]}. Ctrl+C stops it.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    client = Client(args.config)
    method, target, body, content_type = "GET", "/v1/ping", b"", "application/octet-stream"
    if args.command == "list":
        target = "/v1/files"
    elif args.command == "upload":
        source = Path(args.file)
        if source.stat().st_size > client.config.get("max_body_bytes", MAX_BODY):
            raise ValueError("File exceeds configured size limit")
        body = source.read_bytes()
        method, target = "PUT", "/v1/files/" + quote(args.name or source.name, safe="")
    elif args.command == "download":
        if Path(args.out).exists():
            raise ValueError("Output already exists; choose another filename")
        target = "/v1/files/" + quote(args.name, safe="")
    elif args.command == "request":
        method, target, content_type = args.method, "/v1/relay" + args.path, args.content_type
        if not args.path.startswith("/") or args.path.startswith("//"):
            raise ValueError("API path must start with one slash")
        if args.body_file:
            if Path(args.body_file).stat().st_size > client.config.get("max_body_bytes", MAX_BODY):
                raise ValueError("Body exceeds configured size limit")
            body = Path(args.body_file).read_bytes()
    status, data = client.request(method, target, body, content_type)
    if args.command == "download" and 200 <= status < 300:
        with Path(args.out).open("xb") as f:
            f.write(data)
        print(f"Saved {len(data)} bytes to {args.out}")
    else:
        print(data.decode("utf-8", errors="replace"))
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Exception text may contain a file path but never print config/header contents.
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
