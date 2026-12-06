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
  const response = await pagefind.search('runtime-checked mappings');
  const results = await Promise.all(response.results.map(result => result.data()));
  const hasPhrase = results.some(result => 
    result.content && result.content.includes('runtime-checked mappings')
  );
  if (!hasPhrase) throw new Error('Exclusive phrase "runtime-checked mappings" not found in Pagefind search results');
  console.log('Pagefind content check: exclusive phrase "runtime-checked mappings" verified in ' + results.length + ' result(s)');
} finally {
  server.close();
}
