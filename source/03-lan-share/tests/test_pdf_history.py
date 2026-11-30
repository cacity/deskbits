"""Regression checks for discovering old PDF results without altering active jobs."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from pdf_history import load_history, result_file


def write_job(connection, number, status='completed', details=None):
    record = {'filename': f'论文 {number}.pdf', 'options': {'translate': True}}
    if details is not None:
        record = details
    connection.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)', (
        f'{number:032x}', 'fixture', status, 'translating', float(number), float(number),
        json.dumps(record, ensure_ascii=False),
    ))


class PdfHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.data = Path(self.temporary.name) / '含空格的 PDF 数据'
        self.data.mkdir()
        self.connection = sqlite3.connect(self.data / 'jobs.sqlite3')
        self.addCleanup(self.connection.close)
        self.connection.execute('PRAGMA journal_mode=WAL')
        self.connection.execute('CREATE TABLE jobs (id TEXT PRIMARY KEY, fingerprint TEXT, status TEXT, '
                                'stage TEXT, created REAL, updated REAL, details TEXT)')

    def test_old_records_beyond_api_limit_and_live_status_are_preserved(self):
        for number in range(1, 126):
            write_job(self.connection, number, 'running' if number == 1 else 'completed')
        self.connection.commit()
        records, warnings = load_history(self.data)
        self.assertEqual(len(records), 125)
        self.assertFalse(warnings)
        self.assertEqual(records[0]['name'], '论文 125.pdf')
        self.assertEqual(records[-1]['status'], 'running')
        self.assertEqual(self.connection.execute('SELECT status FROM jobs WHERE id=?', (f'{1:032x}',)).fetchone()[0], 'running')

    def test_persisted_batch_and_its_child_filename_are_searchable_offline(self):
        batches = self.data / 'batches'
        batches.mkdir()
        batch_id = 'a' * 32
        batch = {'id': batch_id, 'folder': str(self.data / '批量论文'), 'created': 15,
                 'status': 'completed_with_errors', 'total': 2, 'options': {'translate': True},
                 'files': [{'relative_path': '子目录/旧论文.pdf'}]}
        (batches / (batch_id + '.json')).write_text(json.dumps(batch, ensure_ascii=False), encoding='utf-8')
        records, warnings = load_history(self.data)
        self.assertFalse(warnings)
        self.assertEqual(len(records), 1)
        self.assertIn('旧论文.pdf', records[0]['search'])
        self.assertEqual(records[0]['output'], batches / batch_id / 'results')
        self.assertFalse(records[0]['output'].exists())

    def test_partial_results_from_failed_job_and_deleted_outputs(self):
        write_job(self.connection, 1, 'failed')
        self.connection.commit()
        record = load_history(self.data)[0][0]
        record['output'].mkdir(parents=True)
        for name in ('original.md', 'translated.md', 'polished.md'):
            (record['output'] / name).write_text('synthetic fixture', encoding='utf-8')
        self.assertEqual(result_file(record, True).name, 'polished.md')
        (record['output'] / 'polished.md').unlink()
        self.assertEqual(result_file(record, True).name, 'translated.md')
        (record['output'] / 'translated.md').unlink()
        self.assertIsNone(result_file(record, True))
        self.assertEqual(result_file(record, False).name, 'original.md')

    def test_one_damaged_record_does_not_hide_other_results(self):
        write_job(self.connection, 1)
        self.connection.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?)',
                                ('b' * 32, 'fixture', 'failed', 'parsing', 2, 2, '{bad json'))
        self.connection.commit()
        batches = self.data / 'batches'
        batches.mkdir()
        (batches / 'invalid.json').write_text('{incomplete', encoding='utf-8')
        records, warnings = load_history(self.data)
        self.assertEqual(len(records), 1)
        self.assertIn('2 条记录', warnings[0])

    def test_no_history_does_not_create_a_database_or_start_a_service(self):
        missing = self.data / 'new-install'
        self.assertEqual(load_history(missing), ([], []))
        self.assertFalse(missing.exists())
