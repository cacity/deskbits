"""Offline reading archive for researched batches; never fetches remote content."""
from __future__ import annotations
import html
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

STYLE = """+:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#101114;color:#ededf2;font:16px/1.75 'Microsoft YaHei UI',sans-serif}
main{max-width:1000px;margin:auto;padding:40px 24px}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0 0 10px}a{color:#e2c99c;overflow-wrap:anywhere}
.muted,.meta{color:#a6a7b2;font-size:14px}.card{border:1px solid #303139;border-radius:14px;padding:22px;margin:18px 0;background:#18191e}
.summary{font-size:17px}p{margin:10px 0}details{margin-top:14px}summary{cursor:pointer;color:#c6b69b}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.8 inherit}
input{width:100%;padding:12px;margin:20px 0;background:#1c1d23;color:inherit;border:1px solid #42434e;border-radius:8px;font:inherit}.bad{color:#ecad99}
[hidden]{display:none!important}nav{margin-bottom:24px}code{overflow-wrap:anywhere}footer{color:#a6a7b2;margin-top:24px}
"""

def parse_time(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Archive time requires a UTC offset.')
    return result

def local_stamp(value):
    return parse_time(value).astimezone().strftime('%Y-%m-%d %H:%M:%S %z')

def escape(value):
    return html.escape(str(value or ''), quote=True)

def safe_url(value):
    parsed = urlsplit(str(value or ''))
    return parsed.scheme == 'https' and parsed.hostname in {'x.com', 'www.x.com', 'twitter.com', 'www.twitter.com'} and not parsed.username and not parsed.password

def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as file:
            file.write(text); file.flush(); os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

def page(title, body):
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + escape(title) + '</title><style>' + STYLE + '</style><main>' + body + '</main></html>'

def render_run(record, labels):
    batch = record.get('batch') or {}
    state = record['state']
    body = '<nav><a href="../index.html">← 返回采集记录</a></nav><h1>X 热点采集记录</h1>'
    body += '<p class="meta">采集时间：' + escape(local_stamp(record['checkedAt'])) + ' · ' + escape({'ok': '完整批次', 'partial': '部分结果', 'error': '采集失败'}[state]) + '</p>'
    if record.get('imported'):
        body += '<p class="muted">历史补存：使用原批次时间，不代表现在重新采集或复核。</p>'
    if batch.get('generatedAt'):
        body += '<p class="meta">原批次生成：' + escape(local_stamp(batch['generatedAt'])) + '</p>'
    body += '<p class="meta">关注方向：' + escape(' · '.join(labels.get(x, x) for x in record.get('directions', []))) + '</p>'
    if record.get('note'):
        body += '<div class="card"><p>' + escape(record['note']) + '</p></div>'
    for index, item in enumerate(batch.get('items', []), 1):
        body += '<article class="card"><h2>' + str(index) + '. ' + escape(item.get('title')) + '</h2><p class="meta">' + escape(labels.get(item.get('category'), item.get('category'))) + ' · ' + escape(item.get('author')) + ' · 原帖 ' + escape(local_stamp(item['publishedAt'])) + '</p>'
        body += '<p class="summary">' + escape(item.get('summary')) + '</p>'
        if safe_url(item.get('url')):
            body += '<p><a target="_blank" rel="noopener noreferrer" href="' + escape(item['url']) + '">打开 X 原帖 ↗</a></p>'
        body += '<p class="muted">讨论信号：' + escape(item.get('signal')) + '</p><details><summary>核验说明与已保存原文</summary><p>' + escape(item.get('evidence')) + '</p>'
        body += '<pre>' + escape(item.get('sourceText') or '此条目没有保存原帖正文；以上为当时采集摘要与证据说明。') + '</pre></details></article>'
    body += '<footer>摘要、证据说明和已保存的可见原文可离线阅读；打开 X 原帖需要联网。未保存的全文、图片和视频不会自动补抓。<p><a href="' + escape(record['_stem']) + '.json">原始 JSON</a> · <a href="' + escape(record['_stem']) + '.md">Markdown 文本</a></p></footer>'
    return page('X热点 · ' + local_stamp(record['checkedAt']), body)

def render_markdown(record, labels):
    lines = ['# X 热点采集记录', '', '采集时间：' + local_stamp(record['checkedAt']), '状态：' + record['state'], '说明：' + record.get('note', ''), '']
    if record.get('imported'):
        lines += ['历史补存，保留原批次时间；未重新采集。', '']
    for index, item in enumerate((record.get('batch') or {}).get('items', []), 1):
        lines += [f"## {index}. {item.get('title', '')}", '', labels.get(item.get('category'), item.get('category', '')), '作者：' + item.get('author', ''), '原帖时间：' + item.get('publishedAt', ''), '原帖：' + item.get('url', ''), '', item.get('summary', ''), '', '讨论信号：' + item.get('signal', ''), '核验说明：' + item.get('evidence', ''), '']
        if item.get('sourceText'):
            lines += ['### 已保存可见原文', '', item['sourceText'], '']
    return '\n'.join(lines) + '\n'

def rebuild_index(archive):
    records = []
    for path in archive.glob('*/*.json'):
        record = json.loads(path.read_text(encoding='utf-8'))
        records.append((record, path.relative_to(archive).with_suffix('.html').as_posix()))
    records.sort(key=lambda pair: parse_time(pair[0]['checkedAt']), reverse=True)
    body = '<h1>X 热点采集记录</h1><p class="muted">按采集时间倒序保存。每轮独立记录，重复入选的帖子保留原发布时间；失败记录不会冒充新内容。</p><input id="search" type="search" aria-label="搜索采集记录" placeholder="搜索日期、标题、摘要、作者或方向…"><p id="count" class="meta">共 ' + str(len(records)) + ' 轮</p>'
    labels = {x['id']: x['label'] for x in json.loads(Path(__file__).with_name('hotspot_topics.json').read_text(encoding='utf-8-sig'))}
    for record, href in records:
        items = (record.get('batch') or {}).get('items', [])
        search = ' '.join([local_stamp(record['checkedAt']), record.get('note', '')] + [labels.get(x, x) for x in record.get('directions', [])] + [str(i.get(k, '')) for i in items for k in ('title', 'summary', 'author')])
        body += '<article class="card run" data-search="' + escape(search.lower()) + '"><h2><a href="' + escape(href) + '">' + escape(local_stamp(record['checkedAt'])) + '</a></h2><p class="meta">' + escape({'ok': '完整批次', 'partial': '部分结果', 'error': '采集失败'}[record['state']]) + ' · ' + str(len(items)) + ' 条' + (' · 历史补存' if record.get('imported') else '') + '</p><p>' + escape(record.get('note')) + '</p><p class="muted">' + escape(' / '.join(i.get('title', '') for i in items[:3])) + '</p></article>'
    body += '<script>const rows=[...document.querySelectorAll(".run")];document.getElementById("search").addEventListener("input",e=>{const q=e.target.value.trim().toLowerCase();let n=0;for(const r of rows){r.hidden=!r.dataset.search.includes(q);if(!r.hidden)n++}document.getElementById("count").textContent="显示 "+n+" / "+rows.length+" 轮"});</script>'
    atomic_text(archive / 'index.html', page('X 热点采集记录', body))
    return len(records)

def save_run(destination, batch, checked_at, state, note='', directions=None, imported=False, rebuild=True):
    checked = parse_time(checked_at)
    archive = Path(destination) / 'archive'
    day = checked.astimezone().strftime('%Y-%m-%d')
    stem = checked.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '-' + state
    record = {'version': 1, 'checkedAt': checked_at, 'state': state, 'note': note, 'directions': directions if directions is not None else (batch or {}).get('directions', []), 'imported': imported, 'batch': batch}
    path = archive / day / (stem + '.json')
    # Re-imports are idempotent and never replace a previously saved run.
    if path.exists():
        if rebuild:
            rebuild_index(archive)
        return path
    labels = {x['id']: x['label'] for x in json.loads(Path(__file__).with_name('hotspot_topics.json').read_text(encoding='utf-8-sig'))}
    record_for_page = dict(record, _stem=stem)
    atomic_text(path.with_suffix('.html'), render_run(record_for_page, labels))
    atomic_text(path.with_suffix('.md'), render_markdown(record, labels))
    atomic_text(path, json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    if rebuild:
        rebuild_index(archive)
    return path

def import_history(destination):
    destination = Path(destination)
    known = set()
    for path in (destination / 'archive').glob('*/*.json'):
        record = json.loads(path.read_text(encoding='utf-8'))
        if record.get('batch'):
            known.add(record['batch']['generatedAt'])
    sources = list((destination / 'history').glob('*.json'))
    if (destination / 'latest.json').exists():
        sources.append(destination / 'latest.json')
    for path in sources:
        batch = json.loads(path.read_text(encoding='utf-8-sig'))
        if batch['generatedAt'] in known:
            continue
        state = 'ok' if len(batch.get('items', [])) == 10 else 'partial'
        save_run(destination, batch, batch['generatedAt'], state, batch.get('note', ''), imported=True, rebuild=False)
        known.add(batch['generatedAt'])
    return rebuild_index(destination / 'archive')
