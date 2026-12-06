"""Check local site links, resources, duplicate IDs and guide-index freshness."""
import argparse
import subprocess
import sys
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE = '/semantic-context-engine/'

class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids = []
        self.refs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.ids.append(attrs['id'])
        for key in ('href', 'src'):
            if attrs.get(key):
                self.refs.append(attrs[key])

parser = argparse.ArgumentParser()
parser.add_argument('site', type=Path)
parser.add_argument('guide', type=Path)
args = parser.parse_args()
root = args.site.resolve()
pages = {}
errors = []
for path in sorted(root.rglob('*.html')):
    page = Page()
    page.feed(path.read_text(encoding='utf-8'))
    pages[path.resolve()] = page
    for identifier, count in Counter(page.ids).items():
        if count > 1:
            errors.append(f'{path}: duplicate id {identifier}')

for path, page in pages.items():
    for ref in page.refs:
        uri = urlsplit(ref)
        if uri.scheme or uri.netloc:
            continue
        if uri.path.startswith('/'):
            if not uri.path.startswith(BASE):
                errors.append(f'{path}: path outside site base: {ref}')
                continue
            target = root / unquote(uri.path[len(BASE):])
        else:
            target = path.parent / unquote(uri.path) if uri.path else path
        target = target.resolve()
        if not target.is_relative_to(root):
            errors.append(f'{path}: path outside site root: {ref}')
            continue
        if target.is_dir():
            target = target / 'index.html'
        if not target.is_file():
            errors.append(f'{path}: missing target: {ref}')
        elif uri.fragment:
            target_page = pages.get(target)
            if target_page is None or unquote(uri.fragment) not in target_page.ids:
                errors.append(f'{path}: missing fragment: {ref}')

result = subprocess.run([sys.executable, str(root / 'generate_guide_index.py'), str(args.guide), '--check'], capture_output=True, text=True)
if result.returncode:
    errors.append('Guide index check failed: ' + (result.stderr or result.stdout).strip())
pages_result = subprocess.run([sys.executable, str(root / 'generate_pages_index.py'), '--check'], capture_output=True, text=True)
if pages_result.returncode:
    errors.append('Documentation index check failed: ' + (pages_result.stderr or pages_result.stdout).strip())
if errors:
    print('\n'.join(errors), file=sys.stderr)
    raise SystemExit(1)
print(f'Validated {len(pages)} HTML pages, local links and guide index.')
