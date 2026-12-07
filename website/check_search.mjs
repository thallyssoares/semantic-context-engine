// Exercise the generated Pagefind index against a local, ephemeral server.
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { dirname, resolve, sep } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), 'dist');
const server = createServer(async (req, res) => {
  try {
    const path = resolve(root, '.' + decodeURIComponent(new URL(req.url, 'http://localhost').pathname));
    if (!path.startsWith(root + sep)) { res.writeHead(403).end(); return; }
    const bytes = await readFile(path);
    if (path.endsWith('.wasm')) res.setHeader('content-type', 'application/wasm');
    res.writeHead(200).end(bytes);
  } catch { res.writeHead(404).end(); }
});
await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen));
try {
  const pagefind = await import(pathToFileURL(resolve(root, 'pagefind/pagefind.js')).href);
  await pagefind.options({ basePath: `http://127.0.0.1:${server.address().port}/pagefind/` });
  for (const [query, expected] of [['overrides', '/docs/guides/'], ['payload', '/docs/reference/'], ['allowlisted', '/docs/core-concepts/'], ['migration', '/docs/consumer-guide-index/'], ['runtime-checked', '/docs/consumer-guide-index/'], ['SemanticEngine.sync', '/docs/reference/semantic-engine-sync/'], ['RuntimeView.index', '/docs/reference/runtime-view-index/'], ['RuntimeView.detail', '/docs/reference/runtime-view-detail/'], ['RuntimeView.as_tool', '/docs/reference/runtime-view-as-tool/'], ['storage_from_uri', '/docs/reference/storage-from-uri/'], ['semantic overrides', '/docs/reference/cli-overrides/']]) {
    const response = await pagefind.search(query);
    const results = await Promise.all(response.results.map(result => result.data()));
    if (!results.some(result => result.url.includes(expected))) throw new Error(`Missing ${expected} in search for ${query}`);
    console.log(`Pagefind query ${query}: expected route found`);
  }
} finally {
  server.close();
}
