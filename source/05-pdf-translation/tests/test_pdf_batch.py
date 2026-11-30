from pathlib import Path
import tempfile
import unittest
from fastapi.testclient import TestClient

from pdf_service.api import create_app
from pdf_service.batch import find_pdfs,BatchManager
from pdf_service.engine import JobStore


class FolderTests(unittest.TestCase):
    def test_discovery_and_invalid_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'sub').mkdir()
            (root/'a.PDF').write_bytes(b'%PDF-1.4')
            (root/'not-pdf.txt').write_bytes(b'ignore')
            (root/'sub/a.pdf').write_bytes(b'%PDF-1.4')
            self.assertEqual(len(find_pdfs(root)),1)
            self.assertEqual(len(find_pdfs(root,True)),2)
            with self.assertRaises(ValueError):find_pdfs(root/'missing')

    def test_batch_continues_after_failure_and_reports_separate_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';source.mkdir();(source/'sub').mkdir()
            for name in ('a.pdf','bad.pdf','sub/a.pdf'):(source/name).write_bytes(b'%PDF-1.4'+name.encode())
            store=JobStore(root/'service')
            failing=[True]
            def submit(path,options,existing_id=None):
                if path.name=='bad.pdf' and failing[0]:raise ValueError('bad')
                job,_=store.submit(path,options,path.name)
                output=store.data/'jobs'/job['id']/'output';output.mkdir(exist_ok=True)
                (output/'original.md').write_text('# fixture',encoding='utf-8')
                store.update(job['id'],status='completed',stage='completed',output_dir=str(output))
                return store.get(job['id'])
            manager=BatchManager(store,submit)
            try:
                batch=manager.create(source,{'translate':False},True)
                manager.run(batch['id'])
                result=manager.get(batch['id'])
                self.assertEqual(result['status'],'completed_with_errors')
                self.assertEqual(result['counts']['completed'],2)
                self.assertEqual(result['counts']['failed'],1)
                output=Path(result['output_dir'])
                self.assertEqual(len(list(output.rglob('original.md'))),2)
                self.assertTrue((output/'batch-report.json').is_file())
                completed_ids=[f['job_id'] for f in result['files'] if f['status']=='completed']
                failing[0]=False
                manager.retry(batch['id']);manager.run(batch['id'])
                result=manager.get(batch['id'])
                self.assertEqual(result['status'],'completed')
                self.assertEqual(result['counts']['completed'],3)
                self.assertTrue(all(job_id in [f['job_id'] for f in result['files']] for job_id in completed_ids))
                with self.assertRaises(ValueError):manager.retry(batch['id'])
            finally:store.db.close()

    def test_folder_api_auth_recursive_and_restart_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);source=root/'input';source.mkdir();(source/'one.pdf').write_bytes(b'%PDF-1.4')
            app=create_app(root/'service',start_worker=False,token='test')
            client=TestClient(app);headers={'Authorization':'Bearer test'}
            try:
                self.assertEqual(client.post('/v1/batches/from-folder',json={'folder':str(source)}).status_code,401)
                response=client.post('/v1/batches/from-folder',json={'folder':str(source)},headers=headers)
                self.assertEqual(response.status_code,202)
                batch=response.json()
                self.assertEqual(batch['total'],1)
                self.assertEqual(client.get('/v1/batches/'+batch['id'],headers=headers).status_code,200)
                self.assertEqual(client.post('/v1/batches/'+batch['id']+'/retry',headers=headers).status_code,409)
                other=BatchManager(app.state.store,lambda *args:None)
                self.assertEqual(other.get(batch['id'])['status'],'interrupted')
                self.assertEqual(client.post('/v1/batches/from-folder',json={'folder':str(root/'empty')},headers=headers).status_code,400)
            finally:client.close();app.state.store.db.close()
