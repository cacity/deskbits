import http.client
from pathlib import Path
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.parse import urlencode,quote

from share_server import ShareServer,hash_password


def multipart(parts):
    boundary=b'LightToolsTestBoundary'
    chunks=[]
    for name,filename,content in parts:
        chunks.append(b'--'+boundary+b'\r\n')
        header=f'Content-Disposition: form-data; name="{name}"'
        if filename is not None:header+=f'; filename="{filename}"'
        chunks.extend([header.encode('utf-8')+b'\r\n\r\n',content,b'\r\n'])
    chunks.append(b'--'+boundary+b'--\r\n')
    return b''.join(chunks),'multipart/form-data; boundary='+boundary.decode()


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.folder=Path(self.temp.name)
        self.server=ShareServer(('127.0.0.1',0),self.folder,'test12')
        self.thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':.01},daemon=True);self.thread.start()
        self.base=self.server.base

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join(timeout=2);self.temp.cleanup()

    def request(self,method='GET',path=None,body=None,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        conn.request(method,path or self.base,body=body,headers=headers or {})
        response=conn.getresponse();result=response.status,dict(response.getheaders()),response.read();conn.close();return result

    def upload(self,files,nonce=None,headers=None):
        parts=[('csrf',None,(self.server.upload_nonce if nonce is None else nonce).encode())]
        parts.extend(('files',name,content) for name,content in files)
        body,content_type=multipart(parts)
        return self.request('POST',self.base+'upload',body,{'Content-Type':content_type,**(headers or {})})

    def test_chinese_multi_file_upload_download_and_notice(self):
        content=b'\x00\xff\r\n--random boundary-like bytes\x00'
        status,headers,_=self.upload([('中文 文件.docx',content),('photo.png',b'PNG-fixture')])
        self.assertEqual(status,303);self.assertEqual(self.server.uploads,2)
        self.assertEqual((self.folder/'中文 文件.docx').read_bytes(),content)
        self.assertEqual((self.folder/'photo.png').read_bytes(),b'PNG-fixture')
        notice=self.request(path=headers['Location'])[2]
        self.assertIn('已成功上传 2 个文件'.encode(),notice)
        self.assertEqual(self.request(path=self.base+'download?file='+quote('中文 文件.docx'))[2],content)

    def test_same_name_and_parallel_uploads_never_overwrite(self):
        (self.folder/'same.txt').write_bytes(b'original')
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda value:self.upload([('same.txt',value)]),[b'first',b'second']))
        self.assertTrue(all(response[0]==303 for response in responses))
        self.assertEqual((self.folder/'same.txt').read_bytes(),b'original')
        self.assertEqual({p.read_bytes() for p in self.folder.glob('same*.txt')},{b'original',b'first',b'second'})

    def test_password_required_for_upload(self):
        self.server.password_hash=hash_password('password')
        self.assertEqual(self.upload([('a.txt',b'blocked')])[0],401)
        body=urlencode({'password':'password'}).encode()
        _,headers,_=self.request('POST',self.base+'unlock',body,{'Content-Type':'application/x-www-form-urlencoded'})
        cookie=headers['Set-Cookie'].split(';',1)[0]
        self.assertEqual(self.upload([('a.txt',b'allowed')],headers={'Cookie':cookie})[0],303)
        self.assertEqual((self.folder/'a.txt').read_bytes(),b'allowed')

    def test_upload_disabled_and_wrong_nonce(self):
        self.assertEqual(self.upload([('a.txt',b'x')],nonce='wrong')[0],403)
        self.server.allow_upload=False
        self.assertNotIn('上传到共享文件夹'.encode(),self.request()[2])
        self.assertEqual(self.upload([('a.txt',b'x')])[0],403)
        self.assertFalse(list(self.folder.iterdir()))

    def test_invalid_filenames_and_traversal_are_rejected(self):
        for name in ('../escape.txt','..\\escape.txt','C:stream','CON.txt','a.txt:secret','.hidden','~$lock.docx','trailing.','bad?.txt'):
            self.assertEqual(self.upload([(name,b'bad')])[0],400,name)
        self.assertFalse(list(self.folder.iterdir()))

    def test_limits_and_partial_body_do_not_publish_files(self):
        with patch('share_upload.MAX_UPLOAD_BYTES',30):
            self.assertEqual(self.upload([('a.txt',b'x'*31)])[0],413)
        self.assertEqual(self.upload([(f'{i}.txt',b'x') for i in range(21)])[0],413)
        self.assertFalse(list(self.folder.iterdir()))
        body,kind=multipart([('csrf',None,self.server.upload_nonce.encode()),('files','a.txt',b'partial')])
        status,_,_=self.request('POST',self.base+'upload',body[:-12],{'Content-Type':kind})
        self.assertEqual(status,400)
        self.assertFalse(list(self.folder.iterdir()))

    def test_cross_origin_and_empty_form_rejected(self):
        self.assertEqual(self.upload([('a.txt',b'x')],headers={'Origin':'https://other.example'})[0],403)
        self.assertEqual(self.upload([])[0],400)
        self.assertFalse(list(self.folder.iterdir()))

    def test_get_form_nonce_and_upload_capacity(self):
        form=self.request()[2].decode()
        self.assertIn('name=\'files\'',form)
        self.assertIn(self.server.upload_nonce,form)
        self.server.upload_slots.acquire();self.server.upload_slots.acquire()
        try:self.assertEqual(self.upload([('a.txt',b'x')])[0],429)
        finally:self.server.upload_slots.release();self.server.upload_slots.release()
