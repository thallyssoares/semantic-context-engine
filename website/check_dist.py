"""Check generated static HTML routes, local assets, fragments and search output."""
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

root = (Path(__file__).parent / 'dist').resolve()
base = '/semantic-context-engine/'

class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids = set()
        self.refs = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'): self.ids.add(attrs['id'])
        for key in ('href', 'src'):
            if attrs.get(key): self.refs.append(attrs[key])

pages = {path.resolve(): Page() for path in root.rglob('*.html')}
errors = []
for path, page in pages.items():
    page.feed(path.read_text(encoding='utf-8'))
for path, page in pages.items():
    for ref in page.refs:
        url = urlsplit(ref)
        if url.scheme or url.netloc: continue
        
        if url.path.startswith('/'):
            if not url.path.startswith(base):
                errors.append(f'{path}: path outside base: {ref}')
                continue
            target = root / unquote(url.path[len(base):])
        else:
            target = path.parent / unquote(url.path) if url.path else path
        target = target.resolve()
        if not target.is_relative_to(root):
            errors.append(f'{path}: path outside output: {ref}')
            continue
        if target.is_dir(): target = target / 'index.html'
        if not target.is_file(): errors.append(f'{path}: missing target: {ref}')
        elif url.fragment and target in pages and unquote(url.fragment) not in pages[target].ids:
            errors.append(f'{path}: missing fragment: {ref}')
if not (root / 'pagefind' / 'pagefind.js').is_file():
    errors.append('Pagefind search output is missing')
for slug in ('getting-started', 'core-concepts', 'guides', 'application-integration', 'reference', 'trust'):
    if not (root / 'docs' / slug / 'index.html').is_file(): errors.append(f'Missing documentation route: {slug}')
reference_index_path = (root / 'docs' / 'reference' / 'index.html').resolve()
reference_index = pages.get(reference_index_path)
legacy_reference_anchors = ('imports', 'engine-and-publication', 'runtime', 'selected-configuration-defaults', 'command-line', 'extension-contracts')
if reference_index is None:
    errors.append('Missing Python Reference index for legacy anchor check')
else:
    for anchor in legacy_reference_anchors:
        if anchor not in reference_index.ids:
            errors.append(f'Missing legacy Python Reference anchor: #{anchor}')
        if f'#{anchor}' not in reference_index.refs:
            errors.append(f'Missing Python Reference compatibility link: #{anchor}')
if errors:
    raise SystemExit('\n'.join(errors))
print(f'Validated {len(pages)} generated HTML pages, local links, routes and Pagefind output.')
