"""Verify desktop submission choices without opening windows or using skills."""
from pathlib import Path
from types import SimpleNamespace
import queue
import tempfile
import unittest
from unittest.mock import Mock,patch

from pdf_tool import PdfPanel


def panel_for(path):
    panel=PdfPanel.__new__(PdfPanel)
    panel.path=SimpleNamespace(get=lambda:str(path))
    panel.translate=SimpleNamespace(get=lambda:True)
    panel.polish=SimpleNamespace(get=lambda:False)
    panel.target=SimpleNamespace(get=lambda:'zh-CN')
    panel.provider=SimpleNamespace(get=lambda:'google_free_gtx')
    panel.magpie_model=SimpleNamespace(get=lambda:'')
    panel.recursive=SimpleNamespace(get=lambda:True)
    panel.convert_button=Mock();panel.retry_button=Mock();panel.progress=Mock()
    panel.data=(Path(path) if Path(path).is_dir() else Path(path).parent)/'.desktop-fixture'
    panel.closed=False;panel.events=queue.Queue()
    panel.background=lambda action:action()
    panel.ensure_service=Mock()
    return panel


class DesktopPdfTests(unittest.TestCase):
    def test_single_pdf_starts_service_then_submits_and_polls_direct_api(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'paper.PDF';source.write_bytes(b'%PDF-fixture')
            panel=panel_for(source)
            calls=[]
            def request(path,payload=None):
                panel.ensure_service.assert_called_once()
                calls.append((path,payload))
                if path=='/v1/capabilities':return {'deepseek_configured':False}
                return {'id':'test-job','status':'completed'}
            panel.request=request
            panel.convert()
            self.assertEqual([c[0] for c in calls],['/v1/capabilities','/v1/jobs/from-path','/v1/jobs/test-job'])
            self.assertEqual(calls[1][1],{'path':str(source.resolve()),'translate':True,'polish':False,'target_language':'zh-CN','translation_provider':'google_free_gtx','magpie_model':''})
            self.assertIn('job',[kind for kind,value in list(panel.events.queue)])

    def test_folder_uses_batch_api_and_keeps_recursion_option(self):
        with tempfile.TemporaryDirectory() as temp:
            panel=panel_for(temp)
            panel.request=Mock(side_effect=[{}, {'id':'batch','status':'queued'}, {'id':'batch','status':'completed_with_errors'}])
            panel.convert()
            self.assertEqual(panel.request.call_args_list[1].args,('/v1/batches/from-folder',{
                'folder':str(Path(temp).resolve()),'recursive':True,'translate':True,'polish':False,'target_language':'zh-CN','translation_provider':'google_free_gtx','magpie_model':''}))
            self.assertEqual(panel.request.call_args_list[2].args,('/v1/batches/batch',))

    def test_empty_selection_and_non_pdf_never_submit_current_directory(self):
        with tempfile.TemporaryDirectory() as temp,patch('pdf_tool.messagebox.showerror') as error:
            source=Path(temp)/'note.txt';source.write_text('fixture')
            for selected in ('','   ',source):
                panel=panel_for(selected);panel.request=Mock()
                panel.convert()
                panel.request.assert_not_called();panel.ensure_service.assert_not_called()
            self.assertEqual(error.call_count,3)
