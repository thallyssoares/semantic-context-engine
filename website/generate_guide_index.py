"""Generate or verify the local search index against the public consumer guide."""
import argparse
import json
import re
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('guide', type=Path, help='Path to docs/consumer-guide.md')
parser.add_argument('--check', action='store_true', help='Fail if the index differs')
args = parser.parse_args()
source = args.guide.read_text(encoding='utf-8')
sections, seen = [], {}
current = None
fence_char = None
fence_length = 0
for line in source.splitlines():
    marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line)
    if marker:
        run, suffix = marker.groups()
        if fence_char is None:
            fence_char, fence_length = run[0], len(run)
        elif run[0] == fence_char and len(run) >= fence_length and not suffix.strip():
            fence_char, fence_length = None, 0
    match = re.match(r'^(#{1,6})\s+(.+?)\s*#*\s*$', line) if fence_char is None and marker is None else None
    if match:
        title = match.group(2)
        slug = re.sub(r'[^\w\- ]', '', title.lower()).replace(' ', '-')
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        anchor = slug + (f'-{count}' if count else '')
        current = {'title': title, 'text': title, 'url': 'https://github.com/thallyssoares/semantic-context-engine/blob/main/docs/consumer-guide.md#' + anchor}
        sections.append(current)
    elif current is not None:
        current['text'] += '\n' + line
output = Path(__file__).parent / 'js' / 'guide-index.js'
expected = 'window.sceGuideIndex = ' + json.dumps(sections, ensure_ascii=True) + ';\n'
if args.check:
    if not output.exists() or output.read_text(encoding='utf-8') != expected:
        raise SystemExit('Guide search index is out of date; regenerate it.')
    print(f'Guide index is current ({len(sections)} sections).')
else:
    output.write_text(expected, encoding='utf-8')
    print(f'Generated guide index ({len(sections)} sections).')
