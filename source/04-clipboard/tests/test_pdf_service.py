import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from pdf_service.api import create_app,Options
from pdf_service.engine import JobStore
from pdf_service.translate import translate_markdown,validate_prose,ProviderError,Providers


class MarkdownTests(unittest.TestCase):
    def test_preserves_code_math_images_urls_numbers_and_tables(self):
        markdown='''---
title: Original
---
# Title

Text **bold** with $x=3$ and 12.5 [link](https://example.org/a).
![figure](images/a.jpg)

```python
x = "do not translate"
```
$$
f(x) = 1
$$
| Column | Value |
| --- | --- |
| count | 42 |
<table><tr><td>cell</td></tr></table>
'''
        output=translate_markdown(markdown,lambda s:s.replace('Title','标题').replace('Text','文字').replace('Column','列').replace('cell','单元格'))
        for exact in ('title: Original','**bold**','$x=3$','12.5','(https://example.org/a)','![figure](images/a.jpg)','x = "do not translate"','f(x) = 1','| --- | --- |','42','<table><tr><td>'):
            self.assertIn(exact,output)
        self.assertIn('# 标题',output)
        self.assertIn('<td>单元格</td>',output)

    def test_polishing_implies_translation(self):
        self.assertTrue(Options(polish=True).translate)

    def test_original_numbers_preserved_with_language_reordering(self):
        validate_prose('25 events in November','11月记录了25次事件')
        with self.assertRaises(ProviderError):validate_prose('25 events','记录了26次事件')
        with self.assertRaises(ProviderError):validate_prose('text','<script>text</script>')

    def test_invalid_provider_response_is_not_cached_as_success(self):
        with tempfile.TemporaryDirectory() as temp:
            provider=Providers(Path(temp))
            try:
                with patch.object(provider,'_request',return_value=[[["数量26",'count 25']]]):
                    with self.assertRaises(ProviderError):provider.prose('count 25')
                self.assertFalse(list(Path(temp).glob('*.json')))
                with patch.object(provider,'_request',side_effect=lambda *args,**kwargs:[[[kwargs['params']['q'].replace('count ','数量')]]]):
                    self.assertEqual(provider.prose('count 25'),'数量25')
            finally:provider.close()

    def test_translation_failure_keeps_original_and_retry_reuses_it(self):
        import pymupdf
        import time
        from pdf_service.engine import Engine
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=root/'a.pdf'
            pdf=pymupdf.open();page=pdf.new_page();page.insert_text((40,60),'source');pdf.save(source);pdf.close()
            store=JobStore(root/'service')
            job,_=store.submit(source,Options(translate=True).model_dump(),'a.pdf')
            output=root/'service/jobs'/job['id']/'output';output.mkdir()
            (output/'original.md').write_text('# Source\n\nText with 12 samples.\n',encoding='utf-8')
            engine=Engine(store)
            def wait_terminal():
                deadline=time.monotonic()+5
                while time.monotonic()<deadline:
                    result=store.get(job['id'])
                    if result['status'] in ('failed','completed'):return result
                    time.sleep(.02)
                self.fail('Job did not finish')
            try:
                with patch('pdf_service.engine.Providers.prose',side_effect=ProviderError('Provider test failure')):
                    engine.start();engine.enqueue(job['id'])
                    self.assertEqual(wait_terminal()['status'],'failed')
                self.assertTrue((output/'original.md').is_file())
                self.assertFalse((output/'translated.md').exists())
                with patch('pdf_service.engine.Providers.prose',side_effect=lambda value:value):
                    engine.retry(job['id'])
                    self.assertEqual(wait_terminal()['status'],'completed')
                self.assertTrue((output/'translated.md').is_file())
            finally:engine.close();store.db.close()


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.app=create_app(self.temp.name,start_worker=False,token='test-token')
        self.client=TestClient(self.app)
        self.headers={'Authorization':'Bearer test-token'}

    def tearDown(self):
        self.client.close();self.app.state.store.db.close();self.temp.cleanup()

    def test_auth_and_pdf_validation(self):
        self.assertEqual(self.client.get('/health').status_code,200)
        self.assertEqual(self.client.get('/v1/jobs').status_code,401)
        response=self.client.post('/v1/jobs',headers=self.headers,files={'file':('test.pdf',b'not PDF')})
        self.assertEqual(response.status_code,400)

    def test_upload_dedup_status_and_traversal(self):
        files={'file':('input.pdf',b'%PDF-1.4\nfake for queue-only test')}
        one=self.client.post('/v1/jobs',headers=self.headers,files=files)
        self.assertEqual(one.status_code,202)
        job=one.json()
        two=self.client.post('/v1/jobs',headers=self.headers,files=files).json()
        self.assertEqual(job['id'],two['id']);self.assertTrue(two['reused'])
        self.assertEqual(self.client.get(job['status_url'],headers=self.headers).json()['status'],'queued')
        self.assertEqual(self.client.get('/v1/jobs/'+job['id']+'/bundle',headers=self.headers).status_code,409)
        self.assertEqual(self.client.get('/v1/jobs/'+job['id']+'/files/%2e%2e/input.pdf',headers=self.headers).status_code,404)

    def test_missing_path_and_missing_polish_key(self):
        response=self.client.post('/v1/jobs/from-path',headers=self.headers,json={'path':'relative.pdf'})
        self.assertEqual(response.status_code,400)
        with patch('pdf_service.api.deepseek_key',return_value=''):
            response=self.client.post('/v1/jobs',headers=self.headers,files={'file':('a.pdf',b'%PDF-1.4')},data={'polish':'true'})
            self.assertEqual(response.status_code,503)

    def test_retry_only_failed_and_restart_marks_interrupted(self):
        job=self.client.post('/v1/jobs',headers=self.headers,files={'file':('a.pdf',b'%PDF-1.4')}).json()
        self.assertEqual(self.client.post('/v1/jobs/'+job['id']+'/retry',headers=self.headers).status_code,409)
        self.app.state.store.update(job['id'],status='failed',stage='translating')
        self.assertEqual(self.client.post('/v1/jobs/'+job['id']+'/retry',headers=self.headers).status_code,202)
        other=JobStore(self.temp.name)
        try:self.assertEqual(other.get(job['id'])['status'],'interrupted')
        finally:other.db.close()
