"""Verify published image output and isolation of draft content in separate builds."""
from pathlib import Path
import base64
import hashlib
import os
import shutil
import subprocess
import tempfile
from html.parser import HTMLParser
from urllib.parse import urlsplit, unquote
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parent.parent
PUBLISHED_IMAGE = base64.b64decode('UklGRjoAAABXRUJQVlA4IC4AAAAQAgCdASoMAAwAAUAmJaACdLoB+AH4AAPIAP6uF/9g6m3r35MX/2My3QEflcAA')
DRAFT_IMAGE = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAA0AAAARCAIAAACJnbHLAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAAJ0lEQVQokWP4IKKBhvhFtmAihlF1/NjD5ZkGGuJ/tgUTjarToChcAHbUO4N5dByPAAAAAElFTkSuQmCC')
MARKER = 'SCE_DRAFT_PRIVATE_FIXTURE_8D42'


def inventory(dist):
    result = {}
    for path in dist.rglob('*'):
        if path.is_symlink():
            raise RuntimeError(f'Symlink in build output: {path}')
        if path.is_file():
            digest = hashlib.sha256()
            with path.open('rb') as file:
                for chunk in iter(lambda: file.read(1048576), b''):
                    digest.update(chunk)
            result[str(path.relative_to(dist))] = digest.hexdigest()
    return result


def assert_same_output(baseline, candidate):
    if not baseline or baseline != candidate:
        raise RuntimeError('Build outputs differ with draft present')


def copy_repo(dest):
    shutil.copytree(REPO, dest, symlinks=True,
                    ignore=shutil.ignore_patterns('.git', 'node_modules', 'dist', '.astro'))
    shutil.copytree(REPO / 'website/node_modules', dest / 'website/node_modules',
                    symlinks=True, ignore=shutil.ignore_patterns('.astro', '.vite'))


def fixture(root, slug, draft):
    directory = root / 'website/src/content/blog' / slug
    directory.mkdir(parents=True, exist_ok=False)
    image_name = 'private-draft.png' if draft else 'published-proof.webp'
    (directory / image_name).write_bytes(DRAFT_IMAGE if draft else PUBLISHED_IMAGE)
    meta = 'draft: true\n' if draft else 'draft: false\npublicationDate: "2020-01-01"\ncover: ./published-proof.webp\ncoverAlt: Blue synthetic proof\n'
    (directory / 'index.md').write_text(
        '---\ntitle: ' + (MARKER if draft else 'Published fixture') +
        '\ndescription: Synthetic fixture\nslug: ' + slug +
        '\nauthor: thallys-soares\ncategory: engineering\ntags: [fixture]\n' + meta +
        '---\n' + (MARKER if draft else 'Published fixture body') +
        ('\n![' + MARKER + '](./' + image_name + ')\n' if draft else '\n'))


def main():
    dist = REPO / 'website/dist'
    original = inventory(dist) if dist.is_dir() else None
    with tempfile.TemporaryDirectory(prefix='sce-blog-draft-assets-') as temp:
        temp = Path(temp)
        baseline, draft = temp / 'baseline', temp / 'draft'
        copy_repo(baseline)
        copy_repo(draft)
        fixture(baseline, 'sce-published-fixture-8d42', False)
        fixture(draft, 'sce-published-fixture-8d42', False)
        fixture(draft, 'sce-draft-fixture-8d42', True)
        for root in (baseline, draft):
            subprocess.run(['npm', 'run', 'build'], cwd=root / 'website',
                           check=True, env={**os.environ, 'ASTRO_TELEMETRY_DISABLED': '1'})
        a, b = baseline / 'website/dist', draft / 'website/dist'
        # Reject output symlinks before opening any content.
        baseline_inventory, draft_inventory = inventory(a), inventory(b)
        article = b / 'blog/sce-published-fixture-8d42/index.html'
        if not article.is_file():
            raise RuntimeError('Published article missing')
        category = b / 'blog/category/engineering/index.html'
        empty_category = b / 'blog/category/project-updates/index.html'
        if 'Published fixture' not in category.read_text() or 'No articles published yet.' not in empty_category.read_text():
            raise RuntimeError('Populated or empty category output is incorrect')
        feed = ET.parse(b / 'blog/rss.xml')
        titles = [item.findtext('title') for item in feed.findall('./channel/item')]
        if 'Published fixture' not in titles or MARKER in titles:
            raise RuntimeError('RSS does not contain the expected published-only fixtures')
        class ImageFinder(HTMLParser):
            def __init__(self):
                super().__init__()
                self.sources = []
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == 'img' and attrs.get('alt') == 'Blue synthetic proof':
                    self.sources.append(attrs.get('src'))
        finder = ImageFinder()
        finder.feed(article.read_text())
        if len(finder.sources) != 1 or not finder.sources[0]:
            raise RuntimeError('Published image reference missing or ambiguous')
        url = urlsplit(finder.sources[0])
        if url.scheme or url.netloc:
            raise RuntimeError('Published fixture image points outside the site')
        path = unquote(url.path)
        if '/_astro/' not in path:
            raise RuntimeError('Published image does not point to an emitted asset')
        relative_asset = path.split('/_astro/', 1)[1]
        asset = (b / '_astro' / relative_asset).resolve()
        if not asset.is_relative_to((b / '_astro').resolve()) or not asset.is_file():
            raise RuntimeError('Published image asset is missing or outside dist')
        original_image = draft / 'website/src/content/blog/sce-published-fixture-8d42/published-proof.webp'
        verify = "const s=require('sharp');Promise.all(process.argv.slice(1).map(p=>s(p).ensureAlpha().raw().toBuffer({resolveWithObject:true}))).then(([a,b])=>{if(a.info.width!==b.info.width||a.info.height!==b.info.height||a.data.length!==b.data.length||a.data.some((v,i)=>Math.abs(v-b.data[i])>5))process.exit(1)}).catch(e=>{console.error(e);process.exit(1)})"
        subprocess.run(['node', '-e', verify, str(original_image), str(asset)],
                       cwd=draft / 'website', check=True)
        markers = (MARKER.encode(), b'private-draft.png', b'sce-draft-fixture-8d42')
        for relative_file in draft_inventory:
            file = b / relative_file
            with file.open('rb') as stream:
                data = stream.read()
            if any(marker in data for marker in markers):
                raise RuntimeError(f'Draft marker leaked: {file}')
        assert_same_output(baseline_inventory, draft_inventory)
        leak = b / '_astro/sce-leak-control.opaque'
        leak.write_bytes(DRAFT_IMAGE)
        leak_inventory = inventory(b)
        try:
            assert_same_output(baseline_inventory, leak_inventory)
        except RuntimeError:
            pass  # The same detector must reject the injected leak.
        else:
            raise RuntimeError('Positive leak control was not detected')
    if original is not None and inventory(dist) != original:
        raise RuntimeError('Original output was modified')
    print('PASS: published image emitted; draft excluded; positive control detected')


if __name__ == '__main__':
    main()
