"""Bounded multipart streaming and no-overwrite publication for LAN uploads."""
from pathlib import Path
import os
import re
import tempfile

from python_multipart.multipart import MultipartParser,parse_options_header

MAX_UPLOAD_BYTES=500*1024*1024
MAX_UPLOAD_FILES=20


class UploadError(ValueError):
    def __init__(self,message,status=400):
        super().__init__(message);self.status=status


def valid_filename(name):
    if not name or name.startswith(('.', '~$')) or name.endswith((' ','.')):
        raise UploadError('文件名无效，请去掉开头的点或末尾的空格。')
    if any(ord(c)<32 or c in '<>:"/\\|?*' for c in name):
        raise UploadError('文件名包含不支持的字符或路径。')
    if len(name.encode('utf-16-le'))//2>220:
        raise UploadError('文件名太长，请缩短后重试。')
    if re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])',name.split('.')[0],re.I):
        raise UploadError('文件名为系统保留名称，请改名后重试。')
    return name


def publish_file(source,folder,name):
    name=valid_filename(name)
    original=Path(name)
    for index in range(10000):
        target=folder/(name if index==0 else f'{original.stem} ({index}){original.suffix}')
        try:
            if os.name=='nt':
                # Windows rename fails if the target already exists, on NTFS and FAT.
                os.rename(source,target)
            else:
                os.link(source,target)
                source.unlink()
            return target
        except FileExistsError:
            continue
    raise UploadError('同名文件太多，请修改文件名后重试。',409)


def receive_upload(stream,length,content_type,folder,check_nonce,commit_lock):
    if not 0<length<=MAX_UPLOAD_BYTES:
        raise UploadError('每次上传的文件合计不能超过 500 MB。',413)
    media,params=parse_options_header(content_type)
    boundary=params.get(b'boundary',b'')
    if media!=b'multipart/form-data' or not 1<=len(boundary)<=200:
        raise UploadError('上传请求格式无效，请重新选择文件。')
    with tempfile.TemporaryDirectory(prefix='.upload-',dir=folder) as temp:
        staged=[];active=None;headers={};header_name=bytearray();header_value=bytearray()
        field_name=None;field=bytearray();verified=False;ended=False;parts=0;header_bytes=0;header_count=0

        def part_begin():
            nonlocal headers,header_name,header_value,field_name,field,parts,header_bytes,header_count
            parts+=1
            if parts>MAX_UPLOAD_FILES+1:raise UploadError('每次最多上传 20 个文件。',413)
            headers={};header_name=bytearray();header_value=bytearray();field_name=None;field=bytearray();header_bytes=0;header_count=0

        def header_data(target,data,start,end):
            nonlocal header_bytes
            header_bytes+=end-start
            if header_bytes>16384:raise UploadError('文件信息过长。')
            target.extend(data[start:end])

        def header_end():
            nonlocal header_name,header_value,header_count
            header_count+=1
            if header_count>16:raise UploadError('文件信息无效。')
            key=bytes(header_name).lower()
            if key in headers:raise UploadError('重复的文件信息。')
            headers[key]=bytes(header_value);header_name=bytearray();header_value=bytearray()

        def headers_finished():
            nonlocal active,field_name
            kind,options=parse_options_header(headers.get(b'content-disposition',b''))
            field_name=options.get(b'name')
            if kind!=b'form-data':raise UploadError('上传请求格式无效。')
            if field_name==b'csrf' and b'filename' not in options:
                if verified or staged:raise UploadError('重复的上传校验字段。')
                return
            if field_name!=b'files' or b'filename' not in options:raise UploadError('请选择要上传的文件。')
            if not verified:raise UploadError('上传页面已失效，请刷新页面后重试。',403)
            if len(staged)>=MAX_UPLOAD_FILES:raise UploadError('每次最多上传 20 个文件。',413)
            raw=options[b'filename']
            try:name=raw.decode('utf-8')
            except UnicodeError:raise UploadError('文件名编码无效，请重新选择文件。') from None
            name=valid_filename(name)
            path=Path(temp)/f'part-{len(staged)}'
            active=path.open('xb')
            staged.append((path,name))

        def part_data(data,start,end):
            if active is not None:active.write(data[start:end])
            elif field_name==b'csrf':
                if len(field)+end-start>256:raise UploadError('上传校验无效。',403)
                field.extend(data[start:end])
            else:raise UploadError('上传请求格式无效。')

        def part_end():
            nonlocal active,verified
            if active is not None:active.close();active=None
            elif field_name==b'csrf':
                try:value=field.decode('ascii')
                except UnicodeError:raise UploadError('上传校验无效。',403) from None
                if not check_nonce(value):raise UploadError('上传页面已失效，请刷新页面后重试。',403)
                verified=True

        def on_end():
            nonlocal ended
            ended=True

        parser=MultipartParser(boundary,{
            'on_part_begin':part_begin,'on_header_field':lambda d,s,e:header_data(header_name,d,s,e),
            'on_header_value':lambda d,s,e:header_data(header_value,d,s,e),'on_header_end':header_end,
            'on_headers_finished':headers_finished,'on_part_data':part_data,'on_part_end':part_end,'on_end':on_end})
        try:
            remaining=length
            while remaining:
                chunk=stream.read(min(256*1024,remaining))
                if not chunk:raise UploadError('上传中断，文件尚未保存，请重新上传。')
                parser.write(chunk);remaining-=len(chunk)
            parser.finalize()
            if not ended or active is not None or not staged:raise UploadError('上传未完成，请重新选择文件。')
            published=[]
            with commit_lock:
                try:
                    for source,name in staged:published.append(publish_file(source,folder,name))
                except Exception:
                    for path in published:path.unlink(missing_ok=True)
                    raise
            return published
        finally:
            if active is not None:active.close()
