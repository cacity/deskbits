import http.client
import os
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import quote, urlencode

from share_server import ShareServer, check_password, hash_password, new_token


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name) / "files"
        self.folder.mkdir()
        self.content = b"PK\x03\x04word-test-bytes\r\n"
        (self.folder / "中文 会议纪要.docx").write_bytes(self.content)
        (self.folder / "子目录").mkdir()
        (self.folder / "子目录" / "report.pdf").write_bytes(b"%PDF-test")
        (self.folder / "子目录" / "~$lock.docx").write_bytes(b"hidden-lock")
        (self.folder / ".secret").write_bytes(b"secret")
        (Path(self.temp.name) / "outside.txt").write_bytes(b"outside")
        self.token = new_token()
        self.server = ShareServer(("127.0.0.1", 0), self.folder, self.token)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.base = self.server.base

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, method="GET", path=None, data=None, cookie=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        request_headers = dict(headers or {})
        if cookie:
            request_headers["Cookie"] = cookie
        if data is not None:
            data = urlencode(data).encode()
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request(method, path or self.base, body=data, headers=request_headers)
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def download(self, relative):
        return self.base + "download?file=" + quote(relative, safe="")

    def test_root_and_wrong_links_do_not_disclose_files(self):
        for path in ("/", "/s/wrong/", "/settings.json", "/s/"):
            status, headers, body = self.request(path=path)
            self.assertEqual(status, 404)
            self.assertNotIn("会议纪要".encode(), body)

    def test_manual_path_missing_slash_and_uppercase_redirect(self):
        self.server.base = "/s/ab3k7m/"
        for path in ("/s/ab3k7m", "/S/AB3K7M", "/s/AB3K7M/"):
            status, headers, body = self.request(path=path)
            self.assertEqual(status, 302)
            self.assertEqual(headers["Location"], self.server.base)
        self.server.password_hash = hash_password("correct")
        status, _, body = self.request(path=self.server.base)
        self.assertEqual(status, 200)
        self.assertIn("输入访问密码".encode(), body)

    def test_legacy_mixed_case_token_remains_case_sensitive(self):
        self.server.base = "/s/OldMiXeD123/"
        self.assertEqual(self.request(path="/s/oldmixed123/")[0], 404)
        self.assertEqual(self.request(path="/s/OldMiXeD123")[0], 302)

    def test_listing_chinese_names_nested_files_and_escaping(self):
        (self.folder / "<script>.txt").write_text("x") if os.name != "nt" else None
        status, headers, body = self.request()
        self.assertEqual(status, 200)
        self.assertIn("中文 会议纪要.docx".encode(), body)
        self.assertIn(b"report.pdf", body)
        self.assertNotIn(b".secret", body)
        self.assertNotIn(b"~$lock", body)
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])

    def test_exact_download_bytes_and_utf8_filename(self):
        status, headers, body = self.request(path=self.download("中文 会议纪要.docx"))
        self.assertEqual(status, 200)
        self.assertEqual(body, self.content)
        self.assertIn("filename*=UTF-8''" + quote("中文 会议纪要.docx"), headers["Content-Disposition"])
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.server.downloads, 1)

    def test_head_does_not_download(self):
        status, headers, body = self.request("HEAD", self.download("中文 会议纪要.docx"))
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")
        self.assertEqual(int(headers["Content-Length"]), len(self.content))
        self.assertEqual(self.server.downloads, 0)

    def test_nested_download(self):
        status, _, body = self.request(path=self.download("子目录/report.pdf"))
        self.assertEqual((status, body), (200, b"%PDF-test"))

    def test_traversal_and_windows_special_paths_blocked(self):
        for relative in ("../outside.txt", "/outside.txt", "子目录/../../outside.txt", "..\\outside.txt",
                         "C:/Windows/win.ini", "中文 会议纪要.docx:stream", ".secret", "子目录/~$lock.docx",
                         "子目录/./report.pdf", "子目录//report.pdf", "中文 会议纪要.docx.", "file\x00.txt"):
            self.assertEqual(self.request(path=self.download(relative))[0], 404, relative)

    def test_symlink_or_junction_escape_blocked(self):
        link = self.folder / "escape"
        try:
            link.symlink_to(Path(self.temp.name), target_is_directory=True)
        except OSError:
            if os.name != "nt":
                self.skipTest("symlink not supported")
            import subprocess
            result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), self.temp.name], capture_output=True)
            if result.returncode:
                self.skipTest("symlink and junction unavailable")
        try:
            self.assertEqual(self.request(path=self.download("escape/outside.txt"))[0], 404)
            self.assertNotIn(b"outside.txt", self.request()[2])
        finally:
            if link.is_symlink():
                link.unlink()
            else:
                link.rmdir()

    def test_password_blocks_listing_and_direct_download(self):
        self.server.password_hash = hash_password("测试 password")
        for path in (self.base, self.download("中文 会议纪要.docx")):
            status, _, body = self.request(path=path)
            self.assertEqual(status, 200)
            self.assertIn("输入访问密码".encode(), body)
            self.assertNotIn(self.content, body)
            self.assertNotIn("会议纪要".encode(), body)
        status, headers, _ = self.request("POST", self.base + "unlock", {"password": "测试 password"})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertEqual(self.request(path=self.download("中文 会议纪要.docx"), cookie=cookie)[2], self.content)

    def test_expired_or_forged_cookie_rejected(self):
        self.server.password_hash = hash_password("correct")
        self.server.sessions["expired"] = 0
        for cookie in ("lightshare_session=expired", "lightshare_session=forged"):
            self.assertNotIn("会议纪要".encode(), self.request(cookie=cookie)[2])

    def test_failed_password_limit_and_expiry(self):
        self.server.password_hash = hash_password("correct")
        for _ in range(5):
            self.assertEqual(self.request("POST", self.base + "unlock", {"password": "wrong"})[0], 403)
        self.assertEqual(self.request("POST", self.base + "unlock", {"password": "correct"})[0], 429)
        with self.server.lock:
            self.server.failures["127.0.0.1"].clear()
        self.assertEqual(self.request("POST", self.base + "unlock", {"password": "correct"})[0], 303)

    def test_oversized_or_malformed_login_rejected(self):
        self.assertEqual(self.request("POST", self.base + "unlock", {"password": "x" * 5000})[0], 400)
        self.assertEqual(self.request("POST", self.base + "unlock")[0], 400)
        self.assertEqual(self.request("POST", "/")[0], 404)

    def test_changed_token_invalidates_old_paths(self):
        self.server.base = "/s/" + new_token() + "/"
        self.assertEqual(self.request(path=self.base)[0], 404)
        self.assertEqual(self.request(path=self.server.base)[0], 200)

    def test_password_hash_and_token_properties(self):
        stored = hash_password("p@ss中文")
        self.assertNotIn("p@ss中文", stored)
        self.assertTrue(check_password("p@ss中文", stored))
        self.assertFalse(check_password("wrong", stored))
        self.assertFalse(check_password("wrong", "malformed"))
        self.assertRegex(new_token(), r"^[a-hjkmnp-z2-9]{6}$")
        self.assertNotEqual(new_token(), new_token())

    def test_configurable_token_lengths(self):
        for length in (4, 5, 6, 12, 24, 32):
            token = new_token(length)
            self.assertEqual(len(token), length)
            self.assertTrue(all(c in "abcdefghjkmnpqrstuvwxyz23456789" for c in token))
        for length in (0, 3, 33, True, 4.5, "6"):
            with self.assertRaises(ValueError):
                new_token(length)


if __name__ == "__main__":
    unittest.main()
