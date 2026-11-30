"""Read-only HTTP video library with VLC playlists and byte-range seeking."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import mimetypes
import os
from pathlib import Path
import re
import stat
import threading
from urllib.parse import parse_qs, quote, urlsplit

VIDEO_EXTENSIONS = frozenset('.mp4 .mkv .avi .mov .wmv .flv .webm .m4v .mpeg .mpg .ts .m2ts .3gp .vob .mts'.split())


@dataclass(frozen=True)
class Video:
    relative: str
    size: int
    modified: float


def hidden(name):
    return name.startswith(('.', '~$')) or any(ord(char) < 32 for char in name)


def safe_file(folder, relative):
    if not relative or '\\' in relative or ':' in relative or '\0' in relative:
        return None
    parts = relative.split('/')
    if any(part in ('', '.', '..') or part.endswith((' ', '.')) or hidden(part) for part in parts):
        return None
    current = folder
    try:
        for part in parts:
            current /= part
            if current.is_symlink() or current.is_junction():
                return None
        current = current.resolve(strict=True)
        current.relative_to(folder)
        return current if current.is_file() and current.suffix.casefold() in VIDEO_EXTENSIONS else None
    except (OSError, ValueError):
        return None


def scan_videos(folder):
    folder = Path(folder).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError('请选择视频文件夹。')
    result = []
    errors = []
    for directory, directories, files in os.walk(folder, followlinks=False, onerror=lambda _: errors.append('有子文件夹无法读取')):
        parent = Path(directory)
        directories[:] = [name for name in directories if not hidden(name)
                          and not (parent / name).is_symlink() and not (parent / name).is_junction()]
        for name in files:
            if hidden(name) or Path(name).suffix.casefold() not in VIDEO_EXTENSIONS:
                continue
            path = parent / name
            relative = path.relative_to(folder).as_posix()
            path = safe_file(folder, relative)
            if path is None:
                continue
            try:
                info = path.stat()
            except OSError:
                errors.append('有视频文件无法读取')
                continue
            result.append(Video(relative, info.st_size, info.st_mtime))
    return sorted(result, key=lambda item: item.relative.casefold()), sorted(set(errors))


def byte_range(header, size):
    """Return inclusive bounds; ignore unknown/multipart ranges per HTTP rules."""
    if not header or not header.startswith('bytes=') or ',' in header:
        return None
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', header.strip())
    if not match or not any(match.groups()):
        raise ValueError('Invalid range')
    first, last = match.groups()
    if size == 0:
        raise ValueError('Empty resource')
    if not first:
        length = int(last)
        if length == 0:
            raise ValueError('Empty suffix')
        return max(0, size - length), size - 1
    start = int(first)
    end = min(size - 1, int(last)) if last else size - 1
    if start >= size or start > end:
        raise ValueError('Unsatisfiable range')
    return start, end


def valid_host(value):
    return str(ipaddress.IPv4Address(value.strip()))


class VideoServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 24

    def __init__(self, address, folder, token, host, videos=None):
        self.folder = Path(folder).resolve(strict=True)
        if not self.folder.is_dir():
            raise ValueError('视频路径必须为文件夹。')
        if not re.fullmatch(r'[A-Za-z0-9_-]{20,80}', token):
            raise ValueError('访问码无效。')
        self.base = '/v/' + token + '/'
        self.advertised_host = valid_host(host)
        self.lock = threading.Lock()
        self.videos = tuple(videos if videos is not None else scan_videos(self.folder)[0])
        self.allowed = frozenset(item.relative for item in self.videos)
        self.stopping = threading.Event()
        self.worker_slots = threading.BoundedSemaphore(16)
        self.range_requests = 0
        self.media_requests = 0
        super().__init__(address, VideoHandler)

    def process_request(self, request, address):
        if not self.worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.worker_slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.worker_slots.release()

    def replace_videos(self, videos):
        with self.lock:
            self.videos = tuple(videos)
            self.allowed = frozenset(item.relative for item in videos)

    def origin(self):
        return f'http://{self.advertised_host}:{self.server_port}'

    def playlist_url(self):
        return self.origin() + self.base + 'playlist.m3u'

    def media_url(self, relative, origin=None):
        return (origin or self.origin()) + self.base + 'media?file=' + quote(relative, safe='')

    def playlist(self, origin):
        with self.lock:
            videos = self.videos
        lines = ['#EXTM3U', '#PLAYLIST:VLC 视频库']
        for item in videos:
            lines += ['#EXTINF:-1,' + item.relative, self.media_url(item.relative, origin)]
        return ('\n'.join(lines) + '\n').encode('utf-8')

    def shutdown(self):
        self.stopping.set()
        super().shutdown()


class VideoHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'VLCVideoService/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, TimeoutError, OSError):
            self.close_connection = True

    def reply(self, status, body=b'', content_type='text/plain; charset=utf-8', extra=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            self.close_connection = True

    def request_origin(self):
        try:
            parsed = urlsplit('http://' + self.headers.get('Host', ''))
            host, port = parsed.hostname, parsed.port
            allowed = {'127.0.0.1', self.server.advertised_host, self.connection.getsockname()[0]}
            if host not in allowed or port != self.server.server_port or parsed.path or parsed.username or parsed.password:
                raise ValueError('Invalid host')
            return f'http://{host}:{port}'
        except ValueError:
            return None

    def route(self):
        target = urlsplit(self.path)
        if target.path not in (self.server.base + 'playlist.m3u', self.server.base + 'media'):
            self.reply(404, b'Not found')
            return
        origin = self.request_origin()
        if origin is None:
            self.reply(400, b'Invalid Host header')
            return
        if target.path.endswith('playlist.m3u'):
            self.reply(200, self.server.playlist(origin), 'audio/x-mpegurl; charset=utf-8')
            return
        try:
            parameters = parse_qs(target.query, max_num_fields=2)
            relative, = parameters['file']
        except (ValueError, KeyError):
            self.reply(404, b'Not found')
            return
        with self.server.lock:
            included = relative in self.server.allowed
        path = safe_file(self.server.folder, relative) if included else None
        if path is None:
            self.reply(404, b'Not found')
            return
        try:
            stream = path.open('rb')
        except OSError:
            self.reply(404, b'Not found')
            return
        with stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                self.reply(404, b'Not found')
                return
            size = info.st_size
            etag = f'"{info.st_mtime_ns:x}-{size:x}"'
            range_header = self.headers.get('Range')
            if_range = self.headers.get('If-Range')
            if if_range and if_range != etag:
                try:
                    timestamp = parsedate_to_datetime(if_range)
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    if int(info.st_mtime) > timestamp.timestamp():
                        range_header = None
                except (ValueError, TypeError, OverflowError):
                    range_header = None
            try:
                bounds = byte_range(range_header, size)
            except ValueError:
                self.reply(416, extra={'Content-Range': f'bytes */{size}', 'Accept-Ranges': 'bytes'})
                return
            start, end = bounds if bounds else (0, size-1)
            length = end-start+1
            self.send_response(206 if bounds else 200)
            self.send_header('Content-Type', mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('ETag', etag)
            self.send_header('Last-Modified', formatdate(info.st_mtime, usegmt=True))
            self.send_header('Cache-Control', 'private, no-cache')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if bounds:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            if self.command == 'HEAD':
                return
            with self.server.lock:
                self.server.media_requests += 1
                self.server.range_requests += bool(bounds)
            stream.seek(start)
            while length and not self.server.stopping.is_set():
                block = stream.read(min(256*1024, length))
                if not block:
                    self.close_connection = True
                    return
                self.wfile.write(block)
                length -= len(block)
            if length:
                self.close_connection = True
