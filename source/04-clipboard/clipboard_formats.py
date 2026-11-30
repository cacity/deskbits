"""Lossless clipboard representations plus safe, plain-text previews."""
from html.parser import HTMLParser
import re

FORMAT_NAMES = ('HTML Format','Rich Text Format','Rich Text Format Without Objects',
                'text/markdown','text/x-markdown','Markdown')
MARKDOWN_NAMES = FORMAT_NAMES[3:]


def html_body(raw):
    offsets = {key:int(value) for key,value in re.findall(rb'(StartHTML|EndHTML):(-?\d+)',raw[:4096])}
    start,end = offsets.get(b'StartHTML',-1), offsets.get(b'EndHTML',-1)
    if 0 <= start <= end <= len(raw):
        return raw[start:end]
    return raw.rstrip(b'\0')


class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style'):
            self.hidden += 1
        if tag in ('br','p','div','tr','li','h1','h2','h3'):
            self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style') and self.hidden:
            self.hidden -= 1
    def handle_data(self,data):
        if not self.hidden:
            self.parts.append(data)


def plain_fallback(formats):
    for name in MARKDOWN_NAMES:
        if name in formats:
            return formats[name].rstrip(b'\0').decode('utf-8',errors='replace')
    if 'HTML Format' in formats:
        parser = PlainHTML()
        parser.feed(html_body(formats['HTML Format']).decode('utf-8',errors='replace'))
        return ''.join(parser.parts).strip()
    return ''


def is_markdown(text,formats):
    return any(name in formats for name in MARKDOWN_NAMES) or bool(re.search(
        r'(?m)^(?:#{1,6}\s+|```|~~~|\s*[-*+]\s+\[[ xX]\])|\*\*[^\n]+\*\*|!?\[[^\n]+\]\([^)]+\)', text))


def format_label(clip):
    labels = []
    if is_markdown(clip.summary,clip.formats): labels.append('Markdown')
    if 'HTML Format' in clip.formats: labels.append('HTML')
    if any(name.startswith('Rich Text Format') for name in clip.formats): labels.append('RTF')
    return ' + '.join(labels) or ('图片' if clip.kind=='image' else '纯文字')


def sidecars(base,formats):
    result = {}
    if 'HTML Format' in formats:
        result[base.with_suffix('.html')] = html_body(formats['HTML Format'])
    for name in ('Rich Text Format','Rich Text Format Without Objects'):
        if name in formats:
            result[base.with_suffix('.rtf')] = formats[name].rstrip(b'\0')
            break
    for name in MARKDOWN_NAMES:
        if name in formats:
            result[base.with_suffix('.md')] = formats[name].rstrip(b'\0')
            break
    return result
