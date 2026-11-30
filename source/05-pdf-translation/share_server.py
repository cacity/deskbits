"""Small LAN file exchange server."""
from __future__ import annotations

import hashlib
import hmac
import html
import mimetypes
import os
from pathlib import Path
import secrets
import stat
import threading
import time
from collections import deque
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from network_addresses import lan_addresses
from share_upload import receive_upload,UploadError


TOKEN_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def new_token(length: int = 6) -> str:
    if isinstance(length, bool) or not isinstance(length, int) or not 4 <= length <= 32:
        raise ValueError("随机路径位数需在 4 到 32 之间。")
    return "".join(secrets.choice(TOKEN_ALPHABET) for _ in range(length))


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 260_000)
    return f"pbkdf2_sha256$260000${salt}${value.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        kind, iterations, salt, expected = stored.split("$")
        if kind != "pbkdf2_sha256" or not 100_000 <= int(iterations) <= 1_000_000:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


STYLE = """
:root {color-scheme:light;--ink:#1b3031;--muted:#687b7c;--green:#16756b;--line:#e0e9e6}
*{box-sizing:border-box}body{margin:0;background:#f2f5f1;color:var(--ink);font:15px/1.6 'Segoe UI','Microsoft YaHei',sans-serif}
.shell{max-width:960px;margin:0 auto;padding:40px 24px 64px}.brand{display:flex;align-items:center;gap:11px;font-weight:700;letter-spacing:1px}
.mark{width:34px;height:34px;display:grid;place-items:center;border-radius:10px;background:var(--green);color:#fff;font-size:20px}
.pill{margin-left:auto;color:var(--green);font-size:12px;background:#e3eee7;border:1px solid #d1e2d7;border-radius:30px;padding:4px 12px}
header{margin:48px 0 26px}.eyebrow{font-size:12px;font-weight:700;letter-spacing:2px;color:var(--green)}h1{font-size:34px;line-height:1.3;letter-spacing:-1px;margin:9px 0 12px}
p{color:var(--muted);margin:0}.card{background:white;border:1px solid var(--line);border-radius:18px;box-shadow:0 8px 32px #213b2c05;overflow:hidden}
.toolbar{display:flex;gap:14px;align-items:center;justify-content:space-between;padding:20px 24px;border-bottom:1px solid var(--line)}
.counter{font-size:13px;color:var(--muted)}.refresh{font-size:13px;color:var(--green);text-decoration:none}.row{display:flex;align-items:center;gap:15px;padding:20px 24px;border-bottom:1px solid #edf1ee}.row:last-child{border:0}
.fileicon{flex-shrink:0;width:44px;height:48px;background:#eaf0fc;color:#4265a0;border:1px solid #d8e4f7;border-radius:9px;display:grid;place-items:center;font-weight:700;font-size:11px}
.fileicon.other{background:#eef2ed;color:#5f765c;border-color:#dfe6dc}.details{min-width:0;flex:1}.name{font-size:15px;font-weight:600;overflow-wrap:anywhere}.meta{font-size:12px;color:var(--muted);margin-top:3px;overflow-wrap:anywhere}
.download,button{flex-shrink:0;border:0;border-radius:9px;background:var(--green);color:white;padding:9px 18px;text-decoration:none;font:600 13px/1.5 inherit;cursor:pointer}.download:hover,button:hover{background:#105f57}
.empty{text-align:center;padding:58px 20px}.empty strong{display:block;margin-bottom:7px}.foot{display:flex;justify-content:space-between;gap:10px;margin-top:21px;color:var(--muted);font-size:12px}
.login{max-width:440px;margin:40px auto 0;padding:30px}.login h1{font-size:26px}.login p{font-size:14px;margin-bottom:24px}label{display:block;font-size:13px;font-weight:600;margin-bottom:8px}
.upload{padding:22px 24px;margin-bottom:22px}.upload h2{font-size:18px;margin:0 0 8px}.upload p{font-size:13px;margin-bottom:14px}.upload input[type=file]{padding:10px;background:#f6f9f5;margin:0 0 12px}.notice{background:#e3eee7;color:#145b52;border:1px solid #cbded2;border-radius:10px;padding:13px 18px;margin-bottom:18px}
input{width:100%;border:1px solid #cbd9d3;border-radius:9px;padding:12px;font:inherit;outline:none}input:focus{border-color:var(--green);box-shadow:0 0 0 3px #16756b18}.login button{width:100%;margin-top:16px;padding:12px}.error{color:#b33930;font-size:13px;margin-top:12px}
@media(max-width:600px){.shell{padding:24px 16px}header{margin-top:34px}h1{font-size:28px}.row{padding:17px 15px;gap:11px}.toolbar{padding:16px}.download{padding:8px 12px}.foot{flex-direction:column}.login{padding:24px}.pill{font-size:11px}}
"""


def page(body: str) -> bytes:
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>轻共享 · 局域网文件</title><style>" + STYLE + "</style></head><body>"
            "<main class='shell'><div class='brand'><span class='mark'>↗</span>轻共享"
            "<span class='pill'>● 局域网分享</span></div>" + body + "</main></body></html>").encode("utf-8")


def human_size(size: int) -> str:
    number = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return f"{number:.0f} {unit}" if unit == "B" else f"{number:.1f} {unit}"
        number /= 1024
    return ""


class ShareServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address, folder: Path, token: str, password_hash: str = "", on_event=None,allow_upload=True):
        self.folder = Path(folder).resolve(strict=True)
        if not self.folder.is_dir():
            raise ValueError("共享路径必须是文件夹")
        if not token or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for c in token):
            raise ValueError("无效的分享地址")
        self.base = "/s/" + token + "/"
        self.password_hash = password_hash
        self.on_event = on_event or (lambda _message: None)
        self.sessions: dict[str, float] = {}
        self.failures: dict[str, deque] = {}
        self.lock = threading.Lock()
        self.downloads = 0
        self.uploads = 0
        self.allow_upload = allow_upload
        self.upload_nonce = secrets.token_urlsafe(32)
        self.upload_slots = threading.BoundedSemaphore(2)
        self.upload_lock = threading.Lock()
        self.worker_slots = threading.BoundedSemaphore(32)
        super().__init__(address, ShareHandler)

    def process_request(self, request, client_address):
        if not self.worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.worker_slots.release()

    def safe_file(self, relative: str) -> Path | None:
        # Reject traversal, Windows alternate data streams, junctions and symlinks.
        if not relative or "\\" in relative or ":" in relative or "\x00" in relative:
            return None
        parts = relative.split("/")
        if any(part in ("", ".", "..") or part.endswith((" ", ".")) for part in parts):
            return None
        current = self.folder
        try:
            for part in parts:
                current = current / part
                if current.is_symlink() or current.is_junction():
                    return None
            if not current.resolve().is_relative_to(self.folder) or not current.is_file():
                return None
            return current
        except (OSError, ValueError):
            return None

    def files(self):
        entries = []
        for root, dirs, names in os.walk(self.folder, followlinks=False):
            dirs[:] = [name for name in dirs if not name.startswith(".") and
                       not (Path(root) / name).is_symlink() and not (Path(root) / name).is_junction()]
            for name in names:
                if name.startswith((".", "~$")):
                    continue
                candidate = Path(root) / name
                relative = candidate.relative_to(self.folder).as_posix()
                safe = self.safe_file(relative)
                if safe:
                    try:
                        entries.append((relative, safe.stat()))
                    except OSError:
                        continue
        return sorted(entries, key=lambda item: item[0].casefold())


class ShareHandler(BaseHTTPRequestHandler):
    server: ShareServer
    server_version = "DeskBits"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, format, *args):
        pass  # Never write random access links, cookies or passwords to logs.

    def headers_common(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")

    def reply(self, status, data: bytes, cookie=None, location=None):
        self.send_response(status)
        self.headers_common()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def missing(self):
        self.reply(404, page("<header><h1>链接不存在或已失效</h1><p>随机码可能输入有误，或分享者已更换地址。</p><p>请让分享者点击“复制分享链接”，再打开当前完整地址。</p></header>"))

    def authorized(self):
        if not self.server.password_hash:
            return True
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            key = cookie.get("lightshare_session")
            if not key:
                return False
            with self.server.lock:
                return self.server.sessions.get(key.value, 0) > time.monotonic()
        except CookieError:
            return False

    def login_page(self, message="", status=200):
        error = f"<div class='error' role='alert'>{html.escape(message)}</div>" if message else ""
        self.reply(status, page("<section class='card login'><div class='eyebrow'>PRIVATE SHARE</div>"
                               "<h1>输入访问密码</h1><p>分享者为这些文件设置了密码。</p>"
                               f"<form method='post' action='{self.server.base}unlock'>"
                               "<label for='password'>访问密码</label><input id='password' name='password' type='password' "
                               "autocomplete='current-password' maxlength='256' required autofocus>" + error +
                               "<button type='submit'>进入共享文件夹 →</button></form></section>"))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.route_get()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def canonical_share_path(self, path):
        base = self.server.base
        token = base.split("/")[2]
        # New short codes use lowercase; preserve the case sensitivity of legacy mixed-case tokens.
        def matches(value, expected):
            return value.casefold() == expected.casefold() if token == token.lower() else value == expected
        if matches(path, base.rstrip("/")):
            return base
        if matches(path[:len(base)], base):
            return base + path[len(base):]
        return path

    def route_get(self):
        target = urlsplit(self.path)
        canonical = self.canonical_share_path(target.path)
        if canonical != target.path and canonical in (self.server.base, self.server.base + "download"):
            location = canonical + ("?" + target.query if target.query else "")
            self.reply(302, b"", location=location)
            return
        if target.path not in (self.server.base, self.server.base + "download"):
            self.missing()
            return
        if not self.authorized():
            self.login_page()
            return
        if target.path == self.server.base + "download":
            try:
                args = parse_qs(target.query, max_num_fields=4)
            except ValueError:
                self.missing()
                return
            relative = args.get("file", [""])[0]
            if any(p.startswith((".", "~$")) for p in relative.split("/")):
                self.missing()
                return
            candidate = self.server.safe_file(relative)
            if not candidate:
                self.missing()
                return
            try:
                stream = candidate.open("rb")
            except OSError:
                self.missing()
                return
            with stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    self.missing()
                    return
                self.send_response(200)
                self.headers_common()
                self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
                self.send_header("Content-Disposition", "attachment; filename=download; filename*=UTF-8''" + quote(candidate.name, safe=""))
                self.send_header("Content-Length", str(info.st_size))
                self.end_headers()
                if self.command == "HEAD":
                    return
                remaining = info.st_size
                while remaining:
                    block = stream.read(min(256 * 1024, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
                if remaining == 0:
                    with self.server.lock:
                        self.server.downloads += 1
                    self.server.on_event(f"下载完成：{relative}")
            return
        try:
            entries = self.server.files()
        except OSError:
            self.reply(503, page("<header><h1>文件夹暂时无法访问</h1><p>请联系分享者检查文件夹。</p></header>"))
            return
        rows = []
        for relative, info in entries:
            name = Path(relative).name
            suffix = Path(name).suffix.lower()
            kind = "WORD" if suffix in (".doc", ".docx") else suffix[1:7].upper() or "FILE"
            icon_class = "fileicon" if suffix in (".doc", ".docx") else "fileicon other"
            date = time.strftime("%Y-%m-%d %H:%M", time.localtime(info.st_mtime))
            parent = str(Path(relative).parent)
            meta = f"{human_size(info.st_size)} · {date}"
            if parent != ".":
                meta += " · " + parent
            url = self.server.base + "download?file=" + quote(relative, safe="")
            rows.append(f"<div class='row'><div class='{icon_class}'>{html.escape(kind)}</div>"
                        f"<div class='details'><div class='name'>{html.escape(name)}</div>"
                        f"<div class='meta'>{html.escape(meta)}</div></div><a class='download' href='{url}'>下载 ↓</a></div>")
        listing = "".join(rows) or "<div class='empty'><strong>还没有共享文件</strong><p>分享者添加文件后，刷新此页即可。</p></div>"
        upload_form = ''
        if self.server.allow_upload:
            upload_form=("<section class='card upload'><h2>上传文件</h2><p>把文件发送到这台电脑，其他人也能在下方下载。每次最多 20 个文件、合计 500 MB；同名自动改名。</p>"
                f"<form method='post' action='{self.server.base}upload' enctype='multipart/form-data'>"
                f"<input type='hidden' name='csrf' value='{self.server.upload_nonce}'>"
                "<label for='files'>选择要发送的文件</label><input id='files' name='files' type='file' multiple required>"
                "<button type='submit'>上传到共享文件夹 ↑</button></form></section>")
        notice=''
        try:
            count=int(parse_qs(target.query,max_num_fields=4).get('uploaded',['0'])[0])
            if 1<=count<=20:notice=f"<div class='notice' role='status'>已成功上传 {count} 个文件，可在下方查看或下载。</div>"
        except (ValueError,TypeError):pass
        body = ("<header><div class='eyebrow'>FILES, WITHIN REACH</div><h1>文件，就在这里。</h1>"
                "<p>上传给同事，也把需要的文件下载到你的设备。无需安装软件。</p></header>"+notice+upload_form+"<section class='card'>"
                f"<div class='toolbar'><strong>共享文件</strong><span class='counter'>{len(entries)} 个文件</span>"
                f"<a class='refresh' href='{self.server.base}'>刷新列表 ↻</a></div>{listing}</section>"
                "<div class='foot'><span>轻共享 · 让文件少走一段路</span><span>请与分享者保持在同一局域网</span></div>")
        self.reply(200, page(body))

    def do_POST(self):
        try:
            self.route_post()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def route_post(self):
        target=self.canonical_share_path(urlsplit(self.path).path)
        if target==self.server.base+'upload':
            self.upload_files();return
        if target != self.server.base + "unlock":
            self.missing()
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= 4096 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self.reply(400, page("<p>请求无效，请重新打开分享链接。</p>"))
            return
        client = self.client_address[0]
        now = time.monotonic()
        with self.server.lock:
            self.server.failures = {ip: attempts for ip, attempts in self.server.failures.items()
                                    if attempts and attempts[-1] > now - 300}
            attempts = self.server.failures.setdefault(client, deque(maxlen=5))
            while attempts and attempts[0] <= now - 300:
                attempts.popleft()
            if len(attempts) >= 5:
                self.login_page("尝试次数过多，请 5 分钟后再试。", 429)
                return
            # Reserve a slot before hashing so concurrent attempts share the limit.
            attempts.append(now)
        raw = self.rfile.read(length)
        try:
            password = parse_qs(raw.decode("utf-8"), max_num_fields=4).get("password", [""])[0]
        except (ValueError, UnicodeError):
            self.reply(400, page("<p>请求无效。</p>"))
            return
        if len(password) > 256 or (self.server.password_hash and not check_password(password, self.server.password_hash)):
            self.login_page("密码不正确，请重新输入。", 403)
            return
        key = secrets.token_urlsafe(32)
        with self.server.lock:
            self.server.failures.pop(client, None)
            self.server.sessions = {key: expiry for key, expiry in self.server.sessions.items() if expiry > now}
            if len(self.server.sessions) >= 1000:
                self.server.sessions.pop(next(iter(self.server.sessions)))
            self.server.sessions[key] = now + 8 * 3600
        cookie = f"lightshare_session={key}; Path={self.server.base}; HttpOnly; SameSite=Strict; Max-Age=28800"
        self.reply(303, b"", cookie=cookie, location=self.server.base)

    def upload_files(self):
        if not self.authorized():
            self.discard_small_upload()
            self.login_page('请先输入密码，再选择文件上传。',401);return
        if not self.server.allow_upload:
            self.upload_error('分享者已关闭上传功能。',403,discard=True);return
        origin=self.headers.get('Origin')
        if origin:
            parsed=urlsplit(origin)
            if parsed.scheme!='http' or parsed.netloc.casefold()!=self.headers.get('Host','').casefold():
                self.upload_error('请从当前共享页面选择文件上传。',403,discard=True);return
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1:
            self.upload_error('上传请求缺少有效的文件大小。',411,discard=True);return
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:
            self.upload_error('文件大小无效。',400);return
        if not self.server.upload_slots.acquire(blocking=False):
            self.upload_error('当前上传较多，请稍后重试。',429,discard=True);return
        try:
            self.connection.settimeout(60)
            paths=receive_upload(self.rfile,length,self.headers.get('Content-Type',''),self.server.folder,
                lambda value:hmac.compare_digest(value,self.server.upload_nonce),self.server.upload_lock)
            with self.server.lock:self.server.uploads+=len(paths)
            self.server.on_event(f'收到上传：{len(paths)} 个文件。')
            self.reply(303,b'',location=self.server.base+'?uploaded='+str(len(paths)))
        except UploadError as error:self.upload_error(str(error),error.status)
        except (BrokenPipeError,ConnectionResetError):raise
        except TimeoutError:self.upload_error('上传连接超时，请重新上传。',408)
        except OSError:self.upload_error('文件未能保存，请检查共享目录的写入权限和磁盘空间。',507)
        except ValueError:self.upload_error('上传数据不完整或格式无效，请重试。',400)
        finally:self.server.upload_slots.release()

    def discard_small_upload(self):
        # Closing a Windows socket with an unread POST body can reset it before
        # the browser receives the rejection page. Drain only bounded small bodies.
        try:length=int(self.headers.get('Content-Length','0'))
        except ValueError:return
        if not 0<length<=65536 or self.headers.get('Transfer-Encoding'):return
        timeout=self.connection.gettimeout()
        try:
            self.connection.settimeout(.2)
            self.rfile.read(length)
        except (OSError,TimeoutError):pass
        finally:self.connection.settimeout(timeout)

    def upload_error(self,message,status,discard=False):
        if discard:self.discard_small_upload()
        self.reply(status,page("<header><h1>文件上传未完成</h1><p>"+html.escape(message)+
            f"</p><p><a class='refresh' href='{self.server.base}'>返回共享页面，重新选择文件 →</a></p></header>"))
