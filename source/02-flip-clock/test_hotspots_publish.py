import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hotspots_publish as p

class PublisherChecks(unittest.TestCase):
    def test_fixed_default_feed_directory(self):
        self.assertEqual(p.FEED_DIRECTORY, Path(p.__file__).resolve().parent / 'data' / 'hotspots')
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.root = tempfile.TemporaryDirectory(prefix='FlipClock-hotspots-check-')
        self.destination = Path(self.root.name)
        self.batch = {'version': 1, 'generatedAt': self.now.isoformat(), 'directions': ['ai'], 'note': 'Only one verified item in fixture.', 'items': [self.item(0)]}
    def tearDown(self): self.root.cleanup()
    def item(self, offset):
        when = self.now - timedelta(minutes=10 + offset)
        identifier = ((int(when.timestamp() * 1000) - 1288834974657) << 22) + offset
        return {'id': f'event-{offset}', 'category': 'ai', 'title': '测试标题', 'summary': '测试摘要。', 'author': '@example', 'url': f'https://x.com/example/status/{identifier}', 'publishedAt': when.isoformat(), 'signal': 'Observed metric', 'evidence': 'Fixture only.'}
    def test_atomic_partial(self):
        self.assertEqual(p.publish(self.batch, self.destination, self.now)['items'], 1)
        self.assertEqual(json.loads((self.destination / 'status.json').read_text())['state'], 'partial')
        self.assertFalse(list(self.destination.glob('*.tmp')))
    def test_failure_preserves_feed(self):
        p.publish(self.batch, self.destination, self.now)
        before = (self.destination / 'latest.json').read_bytes()
        p.record_error(self.destination, 'Source unavailable')
        self.assertEqual((self.destination / 'latest.json').read_bytes(), before)
    def test_unchanged_history(self):
        p.publish(self.batch, self.destination, self.now)
        self.assertFalse(p.publish(self.batch, self.destination, self.now + timedelta(minutes=1))['changed'])
        self.assertEqual(len(list((self.destination / 'history').glob('*.json'))), 1)
        archived = list((self.destination / 'archive').glob('*/*.json'))
        self.assertEqual(len(archived), 2)
        self.assertEqual({json.loads(x.read_text(encoding='utf-8'))['batch']['items'][0]['publishedAt'] for x in archived}, {self.batch['items'][0]['publishedAt']})
    def test_archive_failure_record_has_no_fake_new_feed(self):
        p.publish(self.batch, self.destination, self.now)
        before = (self.destination / 'latest.json').read_bytes()
        p.record_error(self.destination, '来源断开 <script>alert(1)</script>')
        records = [json.loads(x.read_text(encoding='utf-8')) for x in (self.destination / 'archive').glob('*/*.json')]
        error = next(x for x in records if x['state'] == 'error')
        self.assertIsNone(error['batch'])
        self.assertEqual((self.destination / 'latest.json').read_bytes(), before)
        self.assertIn('来源断开', (self.destination / 'archive' / 'index.html').read_text(encoding='utf-8'))
    def test_archive_escapes_html_and_retains_visible_original(self):
        self.batch['items'][0].update(title='<script>alert(1)</script>', sourceText='Original text\n第二行 <img src=x onerror=alert(1)>')
        result = p.publish(self.batch, self.destination, self.now)
        page = Path(result['archive']).read_text(encoding='utf-8')
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertIn('&lt;script&gt;', page)
        self.assertIn('&lt;img src=x onerror=alert(1)&gt;', page)
        self.assertIn('Original text\n第二行', Path(result['archive']).with_suffix('.md').read_text(encoding='utf-8'))
        self.assertIn('href="../index.html"', page)
    def test_archive_import_is_idempotent_and_preserves_feed(self):
        p.publish(self.batch, self.destination, self.now)
        before = (self.destination / 'latest.json').read_bytes()
        self.assertEqual(p.import_history(self.destination), 1)
        self.assertEqual(p.import_history(self.destination), 1)
        self.assertEqual((self.destination / 'latest.json').read_bytes(), before)
    def test_size_limits(self):
        for count in (0, 11):
            self.batch['items'] = [self.item(i) for i in range(count)]
            with self.assertRaises(ValueError): p.validate(self.batch, self.now)
        self.batch['items'] = [self.item(i) for i in range(10)]
        self.assertEqual(p.publish(self.batch, self.destination, self.now)['items'], 10)
    def test_duplicates(self):
        self.batch['items'].append(copy.deepcopy(self.batch['items'][0]))
        with self.assertRaises(ValueError): p.validate(self.batch, self.now)
    def test_source_urls(self):
        for url in ['https://evil.test', 'javascript:alert(1)', 'https://x.com/compose/post', 'https://x.com.evil.test/a/status/123']:
            with self.assertRaises(ValueError): p.canonical_url(url)
    def test_timestamp_and_snowflake(self):
        with self.assertRaises(ValueError): p.timestamp('2026-11-03T10:00:00')
        self.batch['items'][0]['publishedAt'] = (self.now - timedelta(hours=2)).isoformat()
        with self.assertRaises(ValueError): p.validate(self.batch, self.now)
    def test_freshness(self):
        for date in [self.now - timedelta(hours=49), self.now + timedelta(hours=1)]:
            self.batch['items'][0]['publishedAt'] = date.isoformat()
            with self.assertRaises(ValueError): p.validate(self.batch, self.now)
    def test_topic_limits(self):
        for topics in [[], ['ai', 'ai'], ['wrong'], [{}]]:
            with self.assertRaises(ValueError): p.directions(topics)
        self.batch['items'][0]['category'] = 'culture'
        with self.assertRaises(ValueError): p.validate(self.batch, self.now)
    def test_expanded_catalog_and_company_feed(self):
        self.assertGreaterEqual(len(p.CATALOG), 60)
        self.assertEqual(len(p.TOPICS), len(p.CATALOG))
        self.assertTrue(all(t['group'] and t['query'] for t in p.CATALOG))
        self.assertEqual(p.directions(list(p.TOPICS)), list(p.TOPICS))
        self.batch['directions'] = ['openai', 'anthropic', 'qwen', 'minimax', 'moonshot']
        self.batch['items'][0]['category'] = 'minimax'
        self.assertEqual(p.publish(self.batch, self.destination, self.now)['items'], 1)
    def test_evidence_and_shortage_note(self):
        del self.batch['note']
        with self.assertRaises(ValueError): p.validate(self.batch, self.now)
        self.batch['note'] = 'Partial'; del self.batch['items'][0]['evidence']
        with self.assertRaises(ValueError): p.validate(self.batch, self.now)
if __name__ == '__main__': unittest.main(verbosity=2)
