"""Regression checks for stalled-looking jobs and the local Magpie adapter."""
from pathlib import Path
import json
import queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
import httpx
from fastapi.testclient import TestClient

from pdf_service.api import Options,create_app
from pdf_service.engine import parser_activity
from pdf_service.translate import Providers,ProviderError,CACHE_PLACEHOLDER,translate_markdown
from pdf_tool import PdfPanel,job_progress_text

MODEL='workbuddy-ai/deepseek-test-fixture'


class ProviderRecoveryTests(unittest.TestCase):
    def test_bare_url_remains_separate_from_translated_punctuation(self):
        source='See https://example.org/research for details.\n'
        def translate(value):
            key=CACHE_PLACEHOLDER.search(value)[0]
            return f'参阅{key}。\n'
        self.assertEqual(translate_markdown(source,translate),'参阅https://example.org/research 。\n')

    def test_missing_markers_retry_as_prose_fragments_without_rewriting_literals(self):
        with tempfile.TemporaryDirectory() as temp:
            provider=Providers(Path(temp),translation_provider='magpie',model=MODEL)
            try:
                def respond(*args,**kwargs):
                    text=json.loads(kwargs['json']['messages'][1]['content'])['text']
                    text=CACHE_PLACEHOLDER.sub('',text).replace('Samples','样本').replace('values','值')
                    return {'choices':[{'finish_reason':'stop','message':{'content':text}}]}
                with patch.object(provider,'_request',side_effect=respond) as request:
                    source='Samples 25 and **values** at $x=3$.\n'
                    expected='样本 25 and **值** at $x=3$.\n'
                    self.assertEqual(translate_markdown(source,provider.prose),expected)
                    self.assertGreater(request.call_count,1)
                    self.assertTrue(all('deepseek-test-fixture' in call.kwargs['json']['model'] for call in request.call_args_list))
            finally:provider.close()

    def test_magpie_preserves_repeated_numbers_math_and_format_with_one_request(self):
        with tempfile.TemporaryDirectory() as temp,patch('pdf_service.translate.deepseek_key',side_effect=AssertionError('Official API must not be used')):
            provider=Providers(Path(temp),polish=True,translation_provider='magpie',model=MODEL)
            provider.client.close();requests=[]
            def respond(request):
                body=json.loads(request.content);requests.append(body)
                self.assertEqual(str(request.url),'http://127.0.0.1:3425/v1/chat/completions')
                self.assertEqual(body['model'],MODEL)
                text=json.loads(body['messages'][1]['content'])['text']
                self.assertNotIn('25',text);self.assertNotIn('$x=3$',text)
                return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':text.replace('Samples','样本')}}]})
            provider.client=httpx.Client(transport=httpx.MockTransport(respond))
            try:
                original='Samples 25 and 25, **values** at 12.5% and $x=3$ [link](https://example.org/a).\n'
                one=translate_markdown(original,provider.prose)
                self.assertEqual(one,original.replace('Samples','样本'))
                self.assertEqual(translate_markdown(original,provider.prose),one)
                self.assertEqual(len(requests),1);self.assertEqual(provider.calls['google'],0)
                self.assertEqual(provider.calls['deepseek'],0);self.assertEqual(provider.calls['cache_hits'],1)
            finally:provider.close()

    def test_truncated_magpie_response_is_not_saved_or_sent_to_other_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            provider=Providers(Path(temp),translation_provider='magpie',model=MODEL)
            try:
                with patch.object(provider,'_request',return_value={'choices':[{'finish_reason':'length','message':{'content':'partial'}}]}) as request:
                    with self.assertRaises(ProviderError):provider.prose('Document text')
                request.assert_called_once();self.assertFalse(list(Path(temp).iterdir()))
            finally:provider.close()

    def test_google_cannot_rewrite_heading_numbers_or_decimal_literals(self):
        with tempfile.TemporaryDirectory() as temp:
            provider=Providers(Path(temp))
            try:
                def respond(*args,**kwargs):return [[[kwargs['params']['q'].replace('Introduction','引言')]]]
                with patch.object(provider,'_request',side_effect=respond):
                    self.assertEqual(provider.prose('1. Introduction 25, 25 and 1,000.5'), '1. 引言 25, 25 and 1,000.5')
            finally:provider.close()

    def test_lost_placeholder_fails_without_saving_incorrect_translation(self):
        with tempfile.TemporaryDirectory() as temp:
            provider=Providers(Path(temp),translation_provider='magpie',model=MODEL)
            try:
                with patch.object(provider,'_request',return_value={'choices':[{'finish_reason':'stop','message':{'content':'样本二十五'}}]}):
                    with self.assertRaises(ProviderError):provider.prose('Samples 25')
                self.assertFalse(list(Path(temp).iterdir()))
            finally:provider.close()

    def test_only_international_deepseek_is_allowed_for_magpie(self):
        for model in ('','workbuddy/deepseek-v4-pro','workbuddy-ai/gpt-test'):
            with self.assertRaises(ValueError):Options(translate=True,translation_provider='magpie',magpie_model=model)

    def test_rate_limit_reports_wait_before_bounded_retry(self):
        with tempfile.TemporaryDirectory() as temp,patch('pdf_service.translate.time.sleep') as sleep:
            provider=Providers(Path(temp));provider.client.close()
            provider.client=Mock();provider.on_status=Mock()
            provider.client.request.side_effect=[httpx.Response(429,headers={'Retry-After':'1'}),httpx.Response(200,json={'ok':True})]
            try:
                self.assertEqual(provider._request('https://translate.googleapis.com/test'),{'ok':True})
                self.assertEqual(provider.client.request.call_count,2)
                self.assertTrue(any('限流' in call.args[0] for call in provider.on_status.call_args_list))
                self.assertTrue(any(call.args==(5,) for call in sleep.call_args_list))
            finally:provider.close()


class JobRecoveryTests(unittest.TestCase):
    def test_old_api_is_rejected_instead_of_silently_using_google(self):
        panel=PdfPanel.__new__(PdfPanel)
        with self.assertRaisesRegex(RuntimeError,'不会回退到 Google'):panel.require_magpie({'translation':'google_free_gtx'})
        panel.require_magpie({'translation_providers':['magpie']})

    def test_failed_submit_resumes_same_job_and_reuses_parser_when_changing_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            app=create_app(temp,start_worker=False,token='test-token')
            headers={'Authorization':'Bearer test-token'}
            try:
                with TestClient(app) as client:
                    file={'file':('fixture.pdf',b'%PDF-1.4 queue-only fixture')}
                    job=client.post('/v1/jobs',headers=headers,files=file).json()
                    output=Path(temp)/'jobs'/job['id']/'output';output.mkdir()
                    (output/'original.md').write_text('# Original\n',encoding='utf-8')
                    (output/'translated.md').write_text('old translation',encoding='utf-8')
                    app.state.store.update(job['id'],status='failed',stage='translating',progress=7)
                    resumed=client.post('/v1/jobs',headers=headers,files=file).json()
                    self.assertEqual(resumed['id'],job['id']);self.assertTrue(resumed['resumed'])
                    changed=client.post('/v1/jobs',headers=headers,files=file,data={'translate':'true','translation_provider':'magpie','magpie_model':MODEL}).json()
                    self.assertNotEqual(changed['id'],job['id']);self.assertEqual(changed['parser_reused_from'],job['id'])
                    new=Path(temp)/'jobs'/changed['id']/'output'
                    self.assertEqual((new/'original.md').read_text(encoding='utf-8'),'# Original\n')
                    self.assertFalse((new/'translated.md').exists())
            finally:app.state.store.db.close()

    def test_failure_is_visible_instead_of_an_unchanging_percent(self):
        text=job_progress_text({'status':'failed','stage':'translating','progress':7,'error':'Provider returned HTTP 429'})
        self.assertIn('处理失败',text);self.assertIn('限流',text);self.assertIn('7%',text)
        running=job_progress_text({'status':'running','stage':'parsing','message':'Layout Predict：2/27','created':0})
        self.assertIn('2/27',running);self.assertNotIn('0%',running)

    def test_parser_activity_reads_actual_latest_substage(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'log.txt'
            path.write_text('Layout Predict: 100%|xxx| 27/27\rMFD Predict:  7%|xx| 2/27',encoding='utf-8')
            self.assertEqual(parser_activity(path),'MFD Predict：2/27')

    def test_poll_reconnect_does_not_submit_a_second_task(self):
        with tempfile.TemporaryDirectory() as temp,patch('pdf_tool.time.sleep'):
            panel=PdfPanel.__new__(PdfPanel);panel.data=Path(temp);panel.events=queue.Queue();panel.closed=False
            panel.request=Mock(side_effect=[OSError('temporary timeout'),{'id':'fixture','status':'completed'}])
            panel.monitor({'id':'fixture','status':'queued'},False)
            self.assertEqual([call.args for call in panel.request.call_args_list],[('/v1/jobs/fixture',),('/v1/jobs/fixture',)])
            self.assertIn('status',[kind for kind,value in list(panel.events.queue)])

    def test_resume_does_not_send_old_google_job_when_magpie_model_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            panel=PdfPanel.__new__(PdfPanel);panel.data=Path(temp);panel.set_busy=Mock();panel.ensure_service=Mock()
            panel.background=lambda action:action();panel.provider=SimpleNamespace(get=lambda:'magpie');panel.magpie_model=SimpleNamespace(get=lambda:'')
            (Path(temp)/'desktop-task.json').write_text(json.dumps({'id':'fixture','folder_mode':False}))
            panel.request=Mock(return_value={'id':'fixture','status':'failed','options':{'translation_provider':'google_free_gtx'}})
            with self.assertRaises(RuntimeError):panel.resume()
            panel.request.assert_called_once_with('/v1/jobs/fixture')
