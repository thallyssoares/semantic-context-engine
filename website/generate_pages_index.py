"""Generate a static search index of the site's documentation pages."""
import argparse
import json
from html.parser import HTMLParser
from pathlib import Path

class Content(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_main = False
        self.in_title = False
        self.title = []
        self.text = []
    def handle_starttag(self, tag, attrs):
        if tag == 'main': self.in_main = True
        if tag == 'title': self.in_title = True
    def handle_endtag(self, tag):
        if tag == 'main': self.in_main = False
        if tag == 'title': self.in_title = False
    def handle_data(self, data):
        if self.in_title: self.title.append(data)
        if self.in_main: self.text.append(data)

parser = argparse.ArgumentParser()
parser.add_argument('--check', action='store_true')
args = parser.parse_args()
root = Path(__file__).parent
pages = []
for path in sorted((root / 'docs').glob('*/index.html')):
    page = Content()
    page.feed(path.read_text(encoding='utf-8'))
    pages.append({'title': ''.join(page.title).strip(), 'text': ' '.join(page.text), 'url': '/semantic-context-engine/docs/' + path.parent.name + '/'})
expected = 'window.scePagesIndex = ' + json.dumps(pages, ensure_ascii=True) + ';\n'
output = root / 'js' / 'pages-index.js'
if args.check:
    if not output.exists() or output.read_text(encoding='utf-8') != expected:
        raise SystemExit('Documentation page index is out of date; regenerate it.')
    print(f'Documentation page index is current ({len(pages)} pages).')
else:
    output.write_text(expected, encoding='utf-8')
    print(f'Generated documentation page index ({len(pages)} pages).')
