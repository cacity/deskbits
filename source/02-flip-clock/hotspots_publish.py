"""Validate researched X items and atomically publish the desktop clock feed.

This script does not scrape X or call paid APIs. An external collector researches public posts and writes a batch for this validator.
No credentials are used.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from hotspots_archive import import_history, save_run

CATALOG = json.loads(Path(__file__).with_name('hotspot_topics.json').read_text(encoding='utf-8-sig'))
TOPICS = {item['id']: item['label'] for item in CATALOG}
DEFAULTS = ['ai', 'tech', 'science']
BASE = Path(os.environ['LOCALAPPDATA']) / 'DesktopFlipClock'
FEED_DIRECTORY = Path(__file__).resolve().parent / 'data' / 'hotspots'

def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Time must be an ISO string.')
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if date.tzinfo is None:
        raise ValueError('Time must include an explicit UTC offset.')
    return date

def directions(values):
    if not isinstance(values, list) or not values or any(not isinstance(x, str) for x in values) or len(set(values)) != len(values) or any(x not in TOPICS for x in values):
        raise ValueError('Choose at least one distinct known direction.')
    return values

def current_preferences():
    path = BASE / 'settings.json'
    data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    return {'enabled': data.get('HotspotsEnabled', True), 'directions': directions(data.get('HotspotDirections', DEFAULTS))}

def canonical_url(value):
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or parsed.hostname not in ('x.com', 'www.x.com', 'twitter.com', 'www.twitter.com') or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError('An HTTPS X source link is required.')
    if not re.fullmatch(r'/(?:[A-Za-z0-9_]+/status/\d+|i/trending/\d+)/?', parsed.path):
        raise ValueError('Use a direct X post or trending-story link.')
    return 'https://x.com' + parsed.path.rstrip('/')

def validate(batch, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(batch, dict) or batch.get('version') != 1:
        raise ValueError('Feed version must be 1.')
    chosen = directions(batch.get('directions'))
    generated = timestamp(batch.get('generatedAt'))
    if generated > now + timedelta(minutes=10) or generated < now - timedelta(hours=2):
        raise ValueError('Batch generation time is stale or in the future.')
    items = batch.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise ValueError('Publish 1 to 10 verified items; use --error when no items can be verified.')
    seen_urls, seen_ids = set(), set()
    for item in items:
        if item.get('category') not in chosen:
            raise ValueError('Item category must be selected for this batch.')
        for field, maximum in [('id', 120), ('title', 90), ('summary', 240), ('author', 100), ('signal', 500)]:
            value = item.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > maximum:
                raise ValueError('Missing or oversized item field: ' + field)
        if not isinstance(item.get('evidence'), str) or not item['evidence'].strip():
            raise ValueError('An evidence note is required for each researched item.')
        if 'sourceText' in item and (not isinstance(item['sourceText'], str) or len(item['sourceText']) > 20000):
            raise ValueError('Saved visible source text must be text of at most 20000 characters.')
        url = canonical_url(item.get('url', ''))
        unique_url = url.lower()
        if unique_url in seen_urls or item['id'] in seen_ids:
            raise ValueError('Duplicate X source or event id.')
        seen_urls.add(unique_url); seen_ids.add(item['id'])
        published = timestamp(item.get('publishedAt'))
        if published > now + timedelta(minutes=10) or published < now - timedelta(hours=48):
            raise ValueError('Post must be within the last 48 hours.')
        post = re.search(r'/status/(\d+)$', url)
        if post:
            snowflake_time = datetime.fromtimestamp(((int(post[1]) >> 22) + 1288834974657) / 1000, timezone.utc)
            if abs((snowflake_time - published).total_seconds()) > 120:
                raise ValueError('Post timestamp disagrees with its X id.')
        item['url'] = url
    if len(items) < 10 and not batch.get('note'):
        raise ValueError('A partial batch must explain why fewer than 10 items were available.')
    return batch

def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n'); file.flush(); os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def publish(batch, destination, now=None):
    now = now or datetime.now(timezone.utc)
    batch = validate(batch, now)
    signature = hashlib.sha256(json.dumps({'directions': batch['directions'], 'items': batch['items']}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    batch['contentHash'] = signature
    old_path = destination / 'latest.json'
    old = json.loads(old_path.read_text(encoding='utf-8')) if old_path.exists() else {}
    changed = old.get('contentHash') != signature
    # Archive every successful collection, including unchanged stories, before
    # replacing the live feed. A failed archive must not erase the prior feed.
    archived = save_run(destination, batch, now.isoformat(), 'ok' if len(batch['items']) == 10 else 'partial', batch.get('note', ''))
    # A new successful check may advance generatedAt even if its stories remain
    # relevant, but publishedAt always retains each original post's timestamp.
    atomic_json(old_path, batch)
    atomic_json(destination / 'status.json', {'checkedAt': now.isoformat(), 'state': 'ok' if len(batch['items']) == 10 else 'partial', 'note': batch.get('note', '')})
    if changed:
        atomic_json(destination / 'history' / (now.strftime('%Y%m%dT%H%M%SZ') + '.json'), batch)
    return {'items': len(batch['items']), 'changed': changed, 'feed': str(old_path), 'archive': str(archived.with_suffix('.html'))}

def record_error(destination, note):
    now = datetime.now(timezone.utc).isoformat()
    atomic_json(destination / 'status.json', {'checkedAt': now, 'state': 'error', 'note': note[:300]})
    save_run(destination, None, now, 'error', note)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path)
    parser.add_argument('--error')
    parser.add_argument('--preferences', action='store_true')
    parser.add_argument('--catalog', action='store_true')
    parser.add_argument('--archive-history', action='store_true', help='Build offline HTML/Markdown records from saved history without changing the live feed.')
    parser.add_argument('--feed-dir', type=Path, default=FEED_DIRECTORY)
    args = parser.parse_args()
    if args.catalog:
        print(json.dumps(CATALOG, ensure_ascii=False)); return
    if args.preferences:
        print(json.dumps(current_preferences(), ensure_ascii=False)); return
    if args.archive_history:
        print(json.dumps({'archivedRuns': import_history(args.feed_dir), 'index': str(args.feed_dir / 'archive' / 'index.html')}, ensure_ascii=False)); return
    if args.error:
        record_error(args.feed_dir, args.error); print('Recorded failure; last successful feed preserved.'); return
    if not args.input:
        parser.error('--input, --error, --preferences, --catalog or --archive-history is required')
    try:
        batch = json.loads(args.input.read_text(encoding='utf-8-sig'))
        prefs = current_preferences()
        if not prefs['enabled']:
            print('Hotspots disabled; no feed was published.'); return
        if batch.get('directions') != prefs['directions']:
            raise ValueError('Directions changed during collection; re-read preferences before publishing.')
        print(json.dumps(publish(batch, args.feed_dir), ensure_ascii=False))
    except (ValueError, OSError, TypeError) as error:
        record_error(args.feed_dir, '本轮核验或读取失败，保留上次结果。')
        raise SystemExit(str(error))

if __name__ == '__main__':
    main()
