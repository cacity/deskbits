import io
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from PIL import Image
from clipboard_history import Clip,HistoryStore,WindowsClipboard
from clipboard_formats import FORMAT_NAMES,html_body,is_markdown


def cf_html(body):
    raw=body.encode('utf-8')
    header='Version:1.0\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\nStartFragment:{:010d}\r\nEndFragment:{:010d}\r\n'
    start=len(header.format(0,0,0,0).encode())
    return header.format(start,start+len(raw),start,start+len(raw)).encode()+raw+b'\0'


class RichClipboardTests(unittest.TestCase):
    def test_rich_persistence_format_sensitive_dedup_and_sidecar_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'history.sqlite3'
            store=HistoryStore(path)
            try:
                rich={'HTML Format':cf_html('<p><b>中文</b></p>'),'Rich Text Format':b'{\\rtf1\\b bold}'}
                first=store.add(Clip('text','中文'.encode(),'中文','Word',rich,b'icon-test'))
                archive=store.archive_file(first)
                self.assertEqual(archive.with_suffix('.html').read_bytes(),'<p><b>中文</b></p>'.encode())
                self.assertEqual(archive.with_suffix('.rtf').read_bytes(),rich['Rich Text Format'])
                other=store.add(Clip('text','中文'.encode(),'中文','Word',{'HTML Format':cf_html('<i>中文</i>')}))
                self.assertNotEqual(first,other)
                self.assertNotEqual(first,store.add(Clip('text','中文'.encode(),'中文')))
                self.assertEqual(first,store.add(Clip('text','中文'.encode(),'中文','Word',dict(reversed(list(rich.items()))))))
                store.close()
                store=HistoryStore(path)
                self.assertEqual(store.get(first).formats,rich)
                store.delete(first)
                self.assertFalse(archive.with_suffix('.html').exists())
                self.assertFalse(archive.with_suffix('.rtf').exists())
                self.assertEqual(store.db.execute('SELECT count(*) FROM clip_formats WHERE clip_id=?',(first,)).fetchone()[0],0)
            finally:store.close()

    def test_markdown_raw_and_registered_markdown_exports(self):
        md='# 标题\r\n\r\n```python\r\nprint(1)\r\n```\r\n'
        self.assertTrue(is_markdown(md,{}))
        with tempfile.TemporaryDirectory() as temp:
            store=HistoryStore(Path(temp)/'history.sqlite3')
            try:
                row=store.add(Clip('text',md.encode(),md))
                file=store.archive_file(row)
                self.assertEqual(file.suffix,'.md')
                self.assertEqual(file.read_bytes(),md.encode())
                explicit=store.add(Clip('text',b'Heading','Heading',formats={'text/markdown':b'# Heading\0'}))
                self.assertEqual(store.archive_file(explicit).read_bytes(),b'# Heading')
                self.assertEqual(store.get(explicit).formats['text/markdown'],b'# Heading\0')
            finally:store.close()

    def test_windows_formats_round_trip_without_plain_text_or_bitmap_priority_loss(self):
        class Api:
            data={}
            def OpenClipboard(self,*args):pass
            def CloseClipboard(self):pass
            def EmptyClipboard(self):self.data={}
            def IsClipboardFormatAvailable(self,k):return k in self.data
            def GetClipboardData(self,k):return self.data[k]
            def SetClipboardData(self,k,value):self.data[k]=value
        backend=WindowsClipboard.__new__(WindowsClipboard)
        backend.cb=Api()
        backend.png,backend.exclude,backend.include,backend.own=100,101,102,103
        backend.owner=None
        backend.rich_ids={name:200+i for i,name in enumerate(FORMAT_NAMES)}
        backend.source_reader=SimpleNamespace(current=lambda:'Word',last_icon=b'')
        html=cf_html('<p><strong>保留</strong><script>hidden</script></p>')
        backend.cb.data={200:html,8:b'not a valid bitmap'}
        clip=backend.read()
        self.assertEqual(clip.kind,'text')
        self.assertEqual(clip.data.decode(),'保留')
        self.assertEqual(clip.formats['HTML Format'],html)
        backend.write(clip)
        self.assertEqual(backend.cb.data[200],html)
        self.assertEqual(backend.cb.data[13],'保留')
        backend.cb.data={201:b'{\\rtf1\\b bold}'}
        clip=backend.read()
        self.assertEqual(clip.data,b'')
        backend.write(clip)
        self.assertEqual(backend.cb.data[201],b'{\\rtf1\\b bold}')
        self.assertNotIn(13,backend.cb.data)

    def test_rich_bytes_count_toward_capacity(self):
        with tempfile.TemporaryDirectory() as temp:
            store=HistoryStore(Path(temp)/'history.sqlite3',max_bytes=60)
            try:
                first=store.add(Clip('text',b'x','x',formats={'Rich Text Format':b'a'*40}))
                archive=store.archive_file(first)
                store.add(Clip('text',b'y','y',formats={'Rich Text Format':b'b'*40}))
                self.assertIsNone(store.get(first))
                self.assertFalse(archive.with_suffix('.rtf').exists())
            finally:store.close()

    def test_native_shell_icon_can_be_encoded_as_png(self):
        import os
        if os.name!='nt':self.skipTest('Windows only')
        from app_icons import shell_icon,known_icon
        for raw in (shell_icon(str(Path(os.environ['WINDIR'])/'System32/notepad.exe')),known_icon('Word')):
            self.assertTrue(raw)
            with Image.open(io.BytesIO(raw)) as icon:
                self.assertEqual(icon.format,'PNG')
                self.assertEqual(icon.size,(32,32))
