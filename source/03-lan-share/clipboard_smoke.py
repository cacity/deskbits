"""Synthetic Windows round-trip test; preserves original memory clipboard formats."""
import io
import tempfile
import time
from pathlib import Path

from PIL import Image
import win32clipboard as cb
from clipboard_history import Clip, ClipboardPanel, open_clipboard


def run():
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    original = []
    open_clipboard(cb)
    try:
        key = cb.EnumClipboardFormats(0)
        while key:
            if key in (2,):  # Bitmap is synthesized again from DIB below.
                key = cb.EnumClipboardFormats(key)
                continue
            value = cb.GetClipboardData(key)
            if not isinstance(value,(bytes,str)):
                raise RuntimeError('Cannot preserve this clipboard format; live test skipped')
            original.append((key,value))
            key = cb.EnumClipboardFormats(key)
    finally:
        cb.CloseClipboard()
    panel = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            panel = ClipboardPanel(root,root,Path(folder))
            def copy(formats):
                with panel.monitor.capture_lock:
                    open_clipboard(cb,panel.backend.owner)
                    try:
                        cb.EmptyClipboard()
                        for key,value in formats:
                            cb.SetClipboardData(key,value)
                    finally:
                        cb.CloseClipboard()

            def await_count(expected):
                until = time.monotonic()+5
                while time.monotonic()<until:
                    root.update()
                    if len(panel.store.list()) == expected:
                        return
                    time.sleep(.05)
                raise AssertionError('Automatic capture did not finish')

            text = '轻工具箱测试\nClipboard test 🙂'
            copy([(13,text)])
            await_count(1)
            import sys
            from clipboard_source import app_name
            assert panel.store.list()[0]['source'] == app_name(sys.executable)
            assert panel.store.list()[0]['source_icon']
            image = Image.new('RGBA',(12,8),(12,34,56,78))
            png = io.BytesIO()
            image.save(png,format='PNG')
            copy([(panel.backend.png,png.getvalue())])
            await_count(2)
            archives = list(panel.store.archive_dir.rglob('*.txt'))
            assert len(archives) == 1 and archives[0].read_bytes().decode('utf-8') == text
            pictures = list(panel.store.archive_dir.rglob('*.png'))
            assert len(pictures) == 1 and pictures[0].read_bytes() == png.getvalue()
            panel.refresh()
            for row in panel.store.list():
                root.update()  # Drain queued capture/list-refresh events before selecting a row.
                panel.tree.selection_set(str(row['id']))
                panel.preview()
                assert app_name(sys.executable) in panel.source_var.get()
                assert panel.selected() == row['id'], 'History row selection was lost'
                panel.restore()
                assert panel.status_var.get().startswith('已恢复'), 'Restore did not finish'
                with panel.monitor.capture_lock:
                    open_clipboard(cb)
                    try:
                        if row['kind']=='text':
                            assert cb.GetClipboardData(13) == text
                        else:
                            with Image.open(io.BytesIO(cb.GetClipboardData(panel.backend.png))) as restored:
                                assert restored.tobytes() == image.tobytes()
                            assert cb.IsClipboardFormatAvailable(8)
                    finally:
                        cb.CloseClipboard()
            assert len(panel.store.list()) == 2
            # Losslessly capture and restore HTML, RTF, and explicitly registered Markdown.
            body='<html><body><b>bold</b><table><tr><td>cell</td></tr></table></body></html>'.encode()
            header='Version:1.0\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\nStartFragment:{:010d}\r\nEndFragment:{:010d}\r\n'
            start=len(header.format(0,0,0,0).encode())
            html=header.format(start,start+len(body),start,start+len(body)).encode()+body
            rich={'HTML Format':html,'Rich Text Format':b'{\\rtf1\\ansi\\b bold\\b0\\par cell}'}
            markdown={'text/markdown':b'# Heading\r\n\r\n**bold**\r\n```python\r\nx=1\r\n```'}
            for count,representations in ((3,rich),(4,markdown)):
                plain='rich text example' if count==3 else '# Heading\r\n\r\n**bold**'
                copy([(13,plain)]+[(panel.backend.rich_ids[name],value) for name,value in representations.items()])
                await_count(count)
                row=panel.store.list()[0]
                assert panel.store.get(row['id']).formats==representations
                root.update()
                panel.refresh()
                panel.tree.selection_set(str(row['id']))
                panel.preview()
                assert panel.tree.item(str(row['id']),'image')
                assert panel.source_label.cget('image')
                panel.restore()
                with panel.monitor.capture_lock:
                    open_clipboard(cb)
                    try:
                        for name,value in representations.items():
                            assert cb.GetClipboardData(panel.backend.rich_ids[name])==value
                    finally:cb.CloseClipboard()
            panel.close()
            panel = None
            # Verify actual disk persistence in a second UI instance.
            panel = ClipboardPanel(root,root,Path(folder))
            assert len(panel.store.list()) == 4
            assert any(panel.store.get(row['id']).formats==rich for row in panel.store.list())
            panel.enabled_var.set(False)
            panel.toggle()
            copy([(13,'not recorded while paused')])
            time.sleep(.5)
            assert len(panel.store.list()) == 4
            panel.close()
            panel = None
        return {'auto_text_capture':'passed','auto_png_capture':'passed','text_restore':'passed',
                'image_restore_png_and_dib':'passed','ui_preview':'passed','restart_persistence':'passed','pause':'passed',
                'classified_archive_files':'passed','clipboard_owner_source':'passed',
                'application_icon_display':'passed','html_rtf_lossless_roundtrip':'passed','markdown_lossless_roundtrip':'passed'}
    finally:
        if panel:
            panel.close()
        open_clipboard(cb)
        try:
            cb.EmptyClipboard()
            for key,value in original:
                cb.SetClipboardData(key,value)
        finally:
            cb.CloseClipboard()
            root.destroy()


if __name__ == '__main__':
    import faulthandler
    faulthandler.dump_traceback_later(15)
    print(run())
