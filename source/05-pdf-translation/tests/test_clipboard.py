import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from clipboard_history import Clip, HistoryStore, ClipboardMonitor, WindowsClipboard, image_clip


class FakeClipboard:
    def __init__(self):
        self.seq = 1
        self.clip = None
        self.busy = False

    def sequence(self):
        return self.seq

    def read(self):
        if self.busy:
            raise OSError('busy')
        return self.clip

    def copy(self, text):
        self.seq += 1
        self.clip = Clip('text',text.encode(),text)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'history.sqlite3'
        self.store = HistoryStore(self.path,max_items=3,max_bytes=1000)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def add(self, text):
        return self.store.add(Clip('text',text.encode(),text))

    def test_unicode_text_survives_restart_and_exact_restore(self):
        value = '中文\n多行\t🙂 ' + 'A'*12000
        # Use the full production limit for this persistence case.
        self.store.max_bytes = 100000
        row_id = self.add(value)
        self.store.set_enabled(False)
        self.store.close()
        self.store = HistoryStore(self.path)
        self.assertEqual(self.store.get(row_id).data.decode(), value)
        self.assertFalse(self.store.enabled())
        self.assertEqual(len(self.store.list('中文')),1)

    def test_dedup_and_recent_order(self):
        with patch('clipboard_history.time.time',side_effect=[1,2,3]):
            first = self.add('first')
            second = self.add('second')
            self.assertEqual(self.add('first'),first)
        self.assertEqual([r['id'] for r in self.store.list()],[first,second])

    def test_retention_count_bytes_delete_clear(self):
        ids = [self.add(str(i)) for i in range(4)]
        self.assertIsNone(self.store.get(ids[0]))
        self.store.delete(ids[1])
        self.assertEqual(len(self.store.list()),2)
        self.store.clear()
        self.store.max_bytes = 5
        self.add('abcd')
        self.add('efgh')
        self.assertEqual(len(self.store.list()),1)
        self.store.clear()
        self.assertEqual(self.store.list(),[])

    def test_image_pixels_and_alpha_persist_and_filter(self):
        image = Image.new('RGBA',(3,2),(12,34,56,78))
        clip = image_clip(image)
        row_id = self.store.add(clip)
        self.add('text')
        self.assertEqual(len(self.store.list(kind='image')),1)
        with Image.open(io.BytesIO(self.store.get(row_id).data)) as restored:
            self.assertEqual(restored.size,image.size)
            self.assertEqual(restored.tobytes(),image.tobytes())

    def test_monitor_pause_resume_and_busy_retry(self):
        backend = FakeClipboard()
        events = []
        monitor = ClipboardMonitor(self.store,backend,events.append)
        monitor.tick()
        self.assertFalse(self.store.list())
        backend.copy('one')
        backend.busy = True
        with self.assertRaises(OSError):
            monitor.tick()
        backend.busy = False
        monitor.tick()
        self.assertEqual(len(self.store.list()),1)
        monitor.set_enabled(False)
        backend.copy('paused')
        monitor.tick()
        monitor.set_enabled(True)
        monitor.tick()
        self.assertEqual(len(self.store.list()),1)
        backend.copy('resumed')
        monitor.tick()
        self.assertEqual(len(self.store.list()),2)

    def test_format_exclusion_and_restore_formats(self):
        # Exercise the actual Windows adapter logic with an isolated fake API.
        class Api:
            data = {}
            def OpenClipboard(self,*args): pass
            def CloseClipboard(self): pass
            def EmptyClipboard(self): self.data = {}
            def IsClipboardFormatAvailable(self,key): return key in self.data
            def GetClipboardData(self,key): return self.data[key]
            def SetClipboardData(self,key,data): self.data[key] = data
        adapter = WindowsClipboard.__new__(WindowsClipboard)
        adapter.cb = Api()
        adapter.png,adapter.exclude,adapter.include,adapter.own = 100,101,102,103
        adapter.owner = None
        adapter.rich_ids = {}
        from types import SimpleNamespace
        adapter.source_reader = SimpleNamespace(current=lambda:'记事本')
        adapter.cb.data = {13:'secret',101:b'anything'}
        self.assertIsNone(adapter.read())
        adapter.cb.data = {13:'secret',102:b'\0\0\0\0'}
        self.assertIsNone(adapter.read())
        adapter.cb.data = {13:'中文'}
        self.assertEqual(adapter.read().data,'中文'.encode())
        self.assertEqual(adapter.read().source,'记事本')
        clip = image_clip(Image.new('RGBA',(2,2),(1,2,3,4)))
        adapter.write(clip)
        self.assertIn(8,adapter.cb.data)
        self.assertEqual(adapter.cb.data[100],clip.data)
        self.assertIsNone(adapter.read())  # Own restores don't reappear as fresh copies.
        adapter.cb.data.pop(103)
        self.assertEqual(adapter.read().data,clip.data)
        adapter.cb.data.pop(100)
        self.assertEqual(adapter.read().kind,'image')  # DIB fallback.

    def test_limits_reject_oversized_item(self):
        with patch('clipboard_history.MAX_ITEM',4):
            with self.assertRaises(ValueError):
                self.add('12345')

    def test_archive_classification_dates_and_exact_content(self):
        value = '中文\r\n完整文字🙂'
        text_id = self.add(value)
        image = image_clip(Image.new('RGBA',(2,3),(1,2,3,4)))
        image_id = self.store.add(image)
        text_path = self.store.archive_file(text_id)
        image_path = self.store.archive_file(image_id)
        self.assertEqual(text_path.read_bytes().decode('utf-8'),value)
        self.assertEqual(image_path.read_bytes(),image.data)
        self.assertEqual(text_path.parent.parent.name,'文字')
        self.assertEqual(image_path.parent.parent.name,'图片')
        self.assertRegex(text_path.parent.name,r'^\d{4}-\d{2}-\d{2}$')
        self.assertEqual(text_path.suffix,'.txt')
        self.assertEqual(image_path.suffix,'.png')
        text_path.unlink()
        self.assertEqual(self.store.archive_file(text_id).read_bytes().decode('utf-8'),value)

    def test_archives_deduplicate_and_delete_with_retention(self):
        self.store.max_items = 1
        first = self.add('first')
        first_path = self.store.archive_file(first)
        self.assertEqual(self.add('first'),first)
        self.assertEqual(len(list(self.store.archive_dir.rglob('*.txt'))),1)
        second = self.add('second')
        self.assertFalse(first_path.exists())
        second_path = self.store.archive_file(second)
        self.store.delete(second)
        self.assertFalse(second_path.exists())
        own = self.store.archive_dir/'my-own-file.txt'
        own.write_text('keep',encoding='utf-8')
        third = self.add('third')
        third_path = self.store.archive_file(third)
        self.store.clear()
        self.assertFalse(third_path.exists())
        self.assertTrue(own.exists())

    def test_legacy_database_exports_without_changing_history(self):
        import hashlib
        import sqlite3
        legacy_path = Path(self.temp.name)/'legacy/history.sqlite3'
        legacy_path.parent.mkdir()
        raw = '历史文字'.encode()
        with sqlite3.connect(legacy_path) as db:
            db.execute('CREATE TABLE clips (id INTEGER PRIMARY KEY,kind TEXT,digest TEXT UNIQUE,data BLOB,summary TEXT,created REAL,used REAL,size INTEGER)')
            db.execute('INSERT INTO clips VALUES (1,?,?,?,?,?,?,?)',('text',hashlib.sha256(raw).hexdigest(),raw,'历史文字',1600000000,1600000001,len(raw)))
        db.close()
        legacy = HistoryStore(legacy_path)
        try:
            self.assertEqual(legacy.get(1).data,raw)
            self.assertEqual(legacy.get(1).source,'')
            self.assertEqual(legacy.list()[0]['source'],'')
            self.assertEqual(legacy.list()[0]['created'],1600000000)
            path = legacy.archive_file(1)
            self.assertEqual(path.read_bytes(),raw)
            self.assertEqual(len(list(legacy.archive_dir.rglob('*.txt'))),1)
        finally:
            legacy.close()

    def test_source_persistence_search_and_latest_copy(self):
        row_id = self.store.add(Clip('text',b'copy','copy','VS Code'))
        self.assertEqual(self.store.get(row_id).source,'VS Code')
        self.assertEqual(len(self.store.list('vs code')),1)
        self.store.close()
        self.store = HistoryStore(self.path)
        self.assertEqual(self.store.list()[0]['source'],'VS Code')
        self.assertEqual(self.store.add(Clip('text',b'copy','copy','Word')),row_id)
        self.assertEqual(self.store.get(row_id).source,'Word')
        self.store.add(Clip('text',b'copy','copy'))
        self.assertEqual(self.store.get(row_id).source,'')

    def test_source_app_names(self):
        from clipboard_source import app_name
        for path,expected in [(r'C:\apps\Code.exe','VS Code'),
                              (r'C:\Windows\notepad.exe','记事本'),(r'C:\Office\WINWORD.EXE','Word'),
                              ('my-app.exe','my-app'),('ApplicationFrameHost.exe',''),('','')]:
            self.assertEqual(app_name(path),expected)

    def test_unknown_owner_and_access_denied_do_not_guess(self):
        from clipboard_source import ClipboardSource
        from unittest.mock import Mock
        reader = ClipboardSource.__new__(ClipboardSource)
        reader.user = Mock()
        reader.kernel = Mock()
        reader.user.GetClipboardOwner.return_value = None
        self.assertEqual(reader.current(),'')
        reader.kernel.OpenProcess.assert_not_called()
        reader.user.GetClipboardOwner.return_value = 123
        def process_id(_hwnd,pointer):
            pointer._obj.value = 456
            return 1
        reader.user.GetWindowThreadProcessId.side_effect = process_id
        reader.kernel.OpenProcess.return_value = None
        self.assertEqual(reader.current(),'')
        reader.kernel.QueryFullProcessImageNameW.assert_not_called()


if __name__ == '__main__':
    unittest.main()
