import { readdir, readFile, realpath, stat } from 'node:fs/promises';
import { dirname, isAbsolute, relative, resolve, sep } from 'node:path';
import sharp from 'sharp';
import { fileURLToPath } from 'node:url';
import { parse } from 'yaml';

export function blogLoader() {
  return {
    name: 'blog-publication-loader',
    async load({ config, parseData, renderMarkdown, store, generateDigest, watcher, logger }) {
      const base = new URL('./src/content/blog/', config.root);
      async function walk(dir) {
        let entries;
        try {
          entries = await readdir(dir, { withFileTypes: true });
        } catch (error) {
          if (error?.code === 'ENOENT') return [];
          throw error;
        }
        entries.sort((a, b) => a.name.localeCompare(b.name));
        const paths: URL[] = [];
        for (const entry of entries) {
          const path = new URL(entry.name + (entry.isDirectory() ? '/' : ''), dir);
          if (entry.isDirectory()) paths.push(...await walk(path));
          else if (entry.isFile() && entry.name === 'index.md' && dir.href !== base.href) paths.push(path);
        }
        return paths;
      }
      async function synchronize() {
      const candidates: Array<{
        file: URL;
        filePath: string;
        data: any;
        contents: string;
        body: string;
      }> = [];
      const slugs = new Set();

      for (const file of await walk(base)) {
        const contents = await readFile(file, 'utf8');
        const match = /^---\s*\r?\n([\s\S]*?)\r?\n---\s*\r?\n?/.exec(contents);
        if (!match) throw new Error(`Missing or invalid frontmatter: ${fileURLToPath(file)}`);
        const raw = parse(match[1]);
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error(`Invalid frontmatter: ${fileURLToPath(file)}`);
        const filePath = fileURLToPath(file);
        const data = await parseData({ id: relative(fileURLToPath(base), filePath), data: raw, filePath });
        if (slugs.has(data.slug)) throw new Error(`Duplicate blog slug: ${data.slug}`);
        slugs.add(data.slug);
        const body = contents.slice(match[0].length);
        candidates.push({ file, filePath, data, contents, body });
      }

      if (candidates.filter(item => !item.data.draft && item.data.featured).length > 1) {
        throw new Error('At most one published article may be featured');
      }
      const prepared = [];
      for (const item of candidates) {
        if (item.data.draft) continue;
        const cover = item.data.cover;
        if (isAbsolute(cover) || cover.includes('\\') || cover.includes('?') || cover.includes('#')) {
          throw new Error(`Cover must be a local article asset: ${item.data.slug}`);
        }
        const articleDir = await realpath(dirname(item.filePath));
        const coverPath = await realpath(resolve(articleDir, cover));
        if (!coverPath.startsWith(articleDir + sep) || !(await stat(coverPath)).isFile()) {
          throw new Error(`Cover must be a local article asset: ${item.data.slug}`);
        }
        const coverMeta = await sharp(coverPath).metadata();
        if (!coverMeta.format || !coverMeta.width || !coverMeta.height) {
          throw new Error(`Cover is not a readable image: ${item.data.slug}`);
        }
        const rendered = await renderMarkdown(item.body, { fileURL: item.file });
        prepared.push({ id: item.data.slug, data: item.data, body: item.body,
          filePath: relative(fileURLToPath(config.root), item.filePath), digest: generateDigest(item.contents),
          rendered, assetImports: [...(rendered.metadata?.imagePaths ?? []), cover],
          imageImports: [['cover']] });
      }

      store.clear();
      for (const item of prepared) store.set(item);

      }
      await synchronize();
      if (watcher) {
        const basePath = fileURLToPath(base);
        watcher.add(basePath);
        let pending = Promise.resolve();
        const refresh = (changedPath: string) => {
          const local = relative(basePath, changedPath);
          if (local.startsWith('..') || isAbsolute(local)) return;
          pending = pending.then(async () => {
            try { await synchronize(); }
            catch (error) {
              store.clear();
              logger.error(`Blog reload failed: ${error instanceof Error ? error.message : String(error)}`);
            }
          });
        };
        watcher.on('add', refresh);
        watcher.on('change', refresh);
        watcher.on('unlink', refresh);
      }
    },
  };
}
