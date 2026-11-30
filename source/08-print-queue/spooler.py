"""Read Windows print queues and delete only explicitly selected jobs."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pywintypes
import win32print


@dataclass(frozen=True)
class PrintJob:
    printer: str
    job_id: int
    document: str
    owner: str
    submitted: str
    status: str
    pages: int
    printed: int
    position: int

    @property
    def key(self):
        return self.printer, self.job_id

    @property
    def identity(self):
        return self.document, self.owner, self.submitted


@dataclass
class Snapshot:
    printers: list[str]
    jobs: list[PrintJob]
    errors: list[str]


@dataclass(frozen=True)
class CancelResult:
    job: PrintJob
    outcome: str
    message: str


STATUS_FLAGS = (
    (0x0001, '已暂停'), (0x0002, '错误'), (0x0004, '正在删除'),
    (0x0008, '正在后台处理'), (0x0010, '正在打印'), (0x0020, '打印机脱机'),
    (0x0040, '缺纸'), (0x0080, '已打印'), (0x0100, '已删除'),
    (0x0200, '需要用户处理'), (0x0400, '正在重新开始'),
    (0x0800, '已完成'), (0x1000, '已保留'), (0x2000, '正在本机处理'),
)


def status_text(raw):
    status = int(raw.get('Status') or 0)
    labels = [label for flag, label in STATUS_FLAGS if status & flag]
    extra = str(raw.get('pStatus') or '').strip()
    if extra and extra not in labels:
        labels.append(extra)
    return ' / '.join(labels) if labels else ('状态 0x%X' % status if status else '等待打印')


def submitted_text(value):
    if value is None:
        return ''
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def job_from_raw(printer, raw):
    return PrintJob(
        printer=printer, job_id=int(raw['JobId']),
        document=str(raw.get('pDocument') or '未命名文档'), owner=str(raw.get('pUserName') or ''),
        submitted=submitted_text(raw.get('Submitted')), status=status_text(raw),
        pages=int(raw.get('TotalPages') or 0), printed=int(raw.get('PagesPrinted') or 0),
        position=int(raw.get('Position') or 0),
    )


def display_time(value):
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo:
            date = date.astimezone()
        return date.strftime('%m-%d %H:%M:%S')
    except (ValueError, TypeError):
        return value or '—'


def error_text(error):
    code = getattr(error, 'winerror', None)
    known = {
        5: '权限不足。自己的任务通常可直接取消；其他用户的任务可能需要管理员权限。',
        1062: 'Windows 打印服务未启动，请先启动 Print Spooler 服务。',
        1722: '无法连接打印服务或打印服务器，请检查网络和服务状态。',
        1801: '打印机已移除或名称无效，请刷新列表。',
        1905: '打印机已删除，请刷新列表。',
    }
    return known.get(code, str(getattr(error, 'strerror', None) or error)) + (f'（错误 {code}）' if code else '')


class WindowsSpooler:
    def __init__(self, api=None):
        self.api = api or win32print

    def snapshot(self, printer=None):
        flags = self.api.PRINTER_ENUM_LOCAL | self.api.PRINTER_ENUM_CONNECTIONS
        names = sorted({p['pPrinterName'] for p in self.api.EnumPrinters(flags, None, 4)}, key=str.casefold)
        jobs, errors = [], []
        for name in ([printer] if printer else names):
            handle = None
            try:
                handle = self.api.OpenPrinter(name)
                offset = 0
                while True:
                    batch = self.api.EnumJobs(handle, offset, 256, 1)
                    jobs.extend(job_from_raw(name, item) for item in batch)
                    if len(batch) < 256:
                        break
                    offset += len(batch)
            except (pywintypes.error, OSError) as error:
                errors.append(name + '：' + error_text(error))
            finally:
                if handle is not None:
                    self.api.ClosePrinter(handle)
        jobs.sort(key=lambda job: (job.printer.casefold(), job.position, job.job_id))
        return Snapshot(names, jobs, errors)

    def cancel(self, jobs):
        results = []
        for expected in jobs:
            handle = None
            try:
                handle = self.api.OpenPrinter(expected.printer)
                try:
                    raw = self.api.GetJob(handle, expected.job_id, 1)
                except pywintypes.error as error:
                    if error.winerror in (2, 87, 1168):
                        results.append(CancelResult(expected, 'gone', '任务已结束或不在队列中。'))
                        continue
                    raise
                current = job_from_raw(expected.printer, raw)
                if current.identity != expected.identity:
                    results.append(CancelResult(expected, 'changed', '任务编号已对应其他任务，请刷新后重新选择。'))
                    continue
                self.api.SetJob(handle, expected.job_id, 0, None, self.api.JOB_CONTROL_DELETE)
                results.append(CancelResult(expected, 'requested', '已向 Windows 提交取消请求。'))
            except (pywintypes.error, OSError) as error:
                results.append(CancelResult(expected, 'error', error_text(error)))
            finally:
                if handle is not None:
                    self.api.ClosePrinter(handle)
        return results
