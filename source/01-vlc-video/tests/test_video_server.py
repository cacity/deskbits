import http.client
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import quote

from video_service.server import VideoServer, scan_videos, byte_range
from video_service.app import load_settings, save_settings


class VideoServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name) / 'videos'
        self.folder.mkdir()
        (self.folder / '子文件夹').mkdir()
        self.name = '子文件夹/中文 视频 & #1.mp4'
        self.data = bytes(range(256)) * 50
        (self.folder / self.name).write_bytes(self.data)
        (self.folder / 'private.txt').write_bytes(b'not a video')
        (self.folder / '.hidden.mp4').write_bytes(b'private')
        (self.folder / 'empty.mkv').write_bytes(b'')
        self.server = VideoServer(('127.0.0.1', 0), self.folder, 'x'*32, '127.0.0.1')
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()
        self.media = self.server.base + 'media?file=' + quote(self.name, safe='')

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(1)
        self.temporary.cleanup()

    def request(self, path=None, method='GET', headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        connection.request(method, path or self.media, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_playlist_contains_unicode_and_real_host_with_encoded_links(self):
        status, headers, body = self.request(self.server.base + 'playlist.m3u')
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b'#EXTM3U'))
        text = body.decode('utf-8')
        self.assertIn(self.name, text)
        self.assertIn(self.server.media_url(self.name), text)
        self.assertNotIn('private.txt', text)
        self.assertNotIn('.hidden', text)
        self.assertIn('mpegurl', headers['Content-Type'])

    def test_full_video_is_streamed_without_attachment(self):
        status, headers, body = self.request()
        self.assertEqual(status, 200)
        self.assertEqual(body, self.data)
        self.assertEqual(headers['Accept-Ranges'], 'bytes')
        self.assertEqual(headers['Content-Type'], 'video/mp4')
        self.assertNotIn('Content-Disposition', headers)

    def test_closed_open_and_suffix_ranges_return_exact_video_bytes(self):
        for header, start, end in [('bytes=5-50', 5, 50), ('bytes=12000-', 12000, 12799), ('bytes=-42', 12758, 12799), ('bytes=12700-999999', 12700, 12799)]:
            with self.subTest(header=header):
                status, headers, body = self.request(headers={'Range': header})
                self.assertEqual(status, 206)
                self.assertEqual(body, self.data[start:end+1])
                self.assertEqual(headers['Content-Range'], f'bytes {start}-{end}/{len(self.data)}')

    def test_concurrent_viewers_have_independent_seek_positions(self):
        def read(index):
            start = index*100
            return self.request(headers={'Range': f'bytes={start}-{start+99}'})
        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(read, range(8)))
        for index, (status, headers, body) in enumerate(responses):
            self.assertEqual(status, 206)
            self.assertEqual(body, self.data[index*100:index*100+100])

    def test_invalid_ranges_are_416_and_unknown_or_multiple_ranges_are_ignored(self):
        for header in ('bytes=99999-', 'bytes=20-10', 'bytes=-0', 'bytes=-', 'bytes=abc-def'):
            status, headers, body = self.request(headers={'Range': header})
            self.assertEqual(status, 416)
            self.assertEqual(headers['Content-Range'], 'bytes */12800')
        for header in ('bytes=0-1,3-4', 'items=2-5'):
            status, _, body = self.request(headers={'Range': header})
            self.assertEqual((status, body), (200, self.data))

    def test_head_reports_same_range_headers_without_body(self):
        status, headers, body = self.request(method='HEAD', headers={'Range': 'bytes=5-50'})
        self.assertEqual(status, 206)
        self.assertEqual(headers['Content-Length'], '46')
        self.assertEqual(body, b'')

    def test_if_range_mismatch_restarts_full_transfer_and_match_seeks(self):
        _, headers, _ = self.request(method='HEAD')
        for validator, expected in [(headers['ETag'], 206), (headers['Last-Modified'], 206), ('"old-version"', 200), ('Thu, 01 Jan 1970 00:00:00 GMT', 200)]:
            status, _, body = self.request(headers={'Range': 'bytes=2-4', 'If-Range': validator})
            self.assertEqual(status, expected)
            self.assertEqual(body, self.data[2:5] if expected == 206 else self.data)

    def test_missing_secret_and_outside_paths_are_never_served(self):
        for path in ('/', '/v/bad/playlist.m3u', self.server.base + 'media?file=..%2Foutside.mp4',
                     self.server.base+'media?file=private.txt', self.server.base+'media?file=C%3A%5Cfile.mp4',
                     self.server.base+'media?file=.hidden.mp4'):
            self.assertEqual(self.request(path)[0], 404)

    def test_unlisted_new_file_needs_refresh_and_deleted_file_returns_404(self):
        (self.folder/'new.mp4').write_bytes(b'new')
        url = self.server.base+'media?file=new.mp4'
        self.assertEqual(self.request(url)[0], 404)
        self.server.replace_videos(scan_videos(self.folder)[0])
        self.assertEqual(self.request(url)[2], b'new')
        (self.folder/self.name).unlink()
        self.assertEqual(self.request()[0], 404)

    def test_host_header_cannot_inject_external_playlist_links(self):
        for host in ('attacker.example:1234', '127.0.0.1:1', f'127.0.0.1:{self.server.server_port}/evil'):
            self.assertEqual(self.request(self.server.base+'playlist.m3u', headers={'Host': host})[0], 400)

    def test_empty_file_and_empty_range_are_handled(self):
        url = self.server.base+'media?file=empty.mkv'
        self.assertEqual(self.request(url)[2], b'')
        self.assertEqual(self.request(url, headers={'Range': 'bytes=0-'})[0], 416)

    def test_ordinary_http_cannot_modify_library(self):
        self.assertEqual(self.request(method='POST')[0], 501)
        self.assertEqual((self.folder/self.name).read_bytes(), self.data)

    def test_symlink_is_not_indexed_or_used_after_file_replacement(self):
        outside = Path(self.temporary.name)/'outside.mp4'
        outside.write_bytes(b'outside')
        candidate = self.folder/self.name
        candidate.unlink()
        try:
            candidate.symlink_to(outside)
        except OSError:
            self.skipTest('Symbolic-link creation unavailable')
        self.assertEqual(self.request()[0], 404)
        self.assertNotIn(self.name, [item.relative for item in scan_videos(self.folder)[0]])


class SettingsTests(unittest.TestCase):
    def test_configuration_survives_restart_and_corruption_is_recoverable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.json'
            settings = load_settings(path)
            settings['folder'] = 'F:/视频'
            save_settings(settings, path)
            self.assertEqual(load_settings(path), settings)
            path.write_text('not json')
            self.assertEqual(load_settings(path)['folder'], '')

    def test_range_larger_than_four_gigabytes_does_not_truncate(self):
        size = 8*1024**3
        self.assertEqual(byte_range('bytes=4294967296-', size), (4294967296, size-1))


if __name__ == '__main__':
    unittest.main()
