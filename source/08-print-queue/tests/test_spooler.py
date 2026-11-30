import sys
from pathlib import Path
import unittest
from unittest.mock import Mock
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pywintypes
from spooler import WindowsSpooler, job_from_raw, status_text, display_time


def raw(job_id=7, document='测试文档.pdf', **changes):
    value = {'JobId': job_id, 'pDocument': document, 'pUserName': 'user',
             'Submitted': datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc),
             'Status': 0, 'TotalPages': 0, 'PagesPrinted': 0, 'Position': job_id}
    value.update(changes)
    return value


class SpoolerTests(unittest.TestCase):
    def api(self):
        api = Mock(PRINTER_ENUM_LOCAL=2, PRINTER_ENUM_CONNECTIONS=4, JOB_CONTROL_DELETE=5)
        api.EnumPrinters.return_value = [{'pPrinterName': 'A'}, {'pPrinterName': 'B'}]
        api.OpenPrinter.side_effect = lambda name: name
        api.EnumJobs.return_value = []
        return api

    def test_reads_both_local_and_connected_printers_without_mutation(self):
        api = self.api()
        snapshot = WindowsSpooler(api).snapshot()
        self.assertEqual(snapshot.printers, ['A', 'B'])
        api.EnumPrinters.assert_called_once_with(6, None, 4)
        api.SetJob.assert_not_called()
        self.assertEqual(api.ClosePrinter.call_count, 2)

    def test_paginates_large_queues_and_keeps_ids_from_other_printers_separate(self):
        api = self.api()
        api.EnumJobs.side_effect = lambda name, offset, count, level: ([raw(i) for i in range(256)] if offset == 0 else [raw(300)])
        snapshot = WindowsSpooler(api).snapshot()
        self.assertEqual(len(snapshot.jobs), 514)
        self.assertEqual(len({job.key for job in snapshot.jobs}), 514)
        self.assertEqual(api.EnumJobs.call_count, 4)

    def test_filter_reads_only_selected_printer(self):
        api = self.api()
        WindowsSpooler(api).snapshot('B')
        api.OpenPrinter.assert_called_once_with('B')

    def test_one_unavailable_printer_does_not_hide_other_jobs(self):
        api = self.api()
        api.EnumJobs.side_effect = lambda name, *args: [raw()] if name == 'A' else (_ for _ in ()).throw(pywintypes.error(1722, 'EnumJobs', 'rpc unavailable'))
        snapshot = WindowsSpooler(api).snapshot()
        self.assertEqual([job.printer for job in snapshot.jobs], ['A'])
        self.assertEqual(len(snapshot.errors), 1)
        self.assertIn('无法连接', snapshot.errors[0])
        self.assertEqual(api.ClosePrinter.call_count, 2)

    def test_cancel_issues_delete_for_only_selected_printer_and_id(self):
        api = self.api()
        api.GetJob.return_value = raw()
        job = job_from_raw('B', raw())
        result = WindowsSpooler(api).cancel([job])
        self.assertEqual(result[0].outcome, 'requested')
        api.SetJob.assert_called_once_with('B', 7, 0, None, 5)
        api.ClosePrinter.assert_called_once_with('B')

    def test_reused_job_id_never_cancels_new_document(self):
        api = self.api()
        api.GetJob.return_value = raw(document='另一份文件.pdf')
        result = WindowsSpooler(api).cancel([job_from_raw('A', raw())])
        self.assertEqual(result[0].outcome, 'changed')
        api.SetJob.assert_not_called()

    def test_cancel_of_disappeared_job_is_reported_without_deleting_anything(self):
        api = self.api()
        api.GetJob.side_effect = pywintypes.error(87, 'GetJob', 'no job')
        result = WindowsSpooler(api).cancel([job_from_raw('A', raw())])
        self.assertEqual(result[0].outcome, 'gone')
        api.SetJob.assert_not_called()
        api.ClosePrinter.assert_called_once()

    def test_permission_failure_is_per_job_and_does_not_stop_other_cancellations(self):
        api = self.api()
        api.GetJob.side_effect = lambda handle, job_id, level: raw(job_id)
        api.SetJob.side_effect = [pywintypes.error(5, 'SetJob', 'denied'), None]
        result = WindowsSpooler(api).cancel([job_from_raw('A', raw(7)), job_from_raw('A', raw(8))])
        self.assertEqual([item.outcome for item in result], ['error', 'requested'])
        self.assertIn('权限不足', result[0].message)
        self.assertEqual(api.ClosePrinter.call_count, 2)

    def test_status_flags_zero_and_missing_values(self):
        self.assertEqual(status_text({}), '等待打印')
        self.assertIn('缺纸', status_text({'Status': 0x42}))
        self.assertIn('错误', status_text({'Status': 0x42}))
        self.assertEqual(status_text({'Status': 0x8000}), '状态 0x8000')
        job = job_from_raw('A', {'JobId': 1})
        self.assertEqual(job.pages, 0)
        self.assertEqual(display_time(job.submitted), '—')

    def test_handle_closes_even_when_windows_job_control_fails(self):
        api = self.api()
        api.GetJob.return_value = raw()
        api.SetJob.side_effect = pywintypes.error(1722, 'SetJob', 'connection lost')
        self.assertEqual(WindowsSpooler(api).cancel([job_from_raw('A', raw())])[0].outcome, 'error')
        api.ClosePrinter.assert_called_once_with('A')


if __name__ == '__main__':
    unittest.main()
