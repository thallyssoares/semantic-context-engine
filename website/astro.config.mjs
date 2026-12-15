import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';
import sitemap from '@astrojs/sitemap';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parse } from 'yaml';

// Read the content collection's own metadata so the generated sitemap can
// omit only local article routes whose declared canonical points elsewhere.
// This stays data-driven as articles are added or removed.
const blogRoot = fileURLToPath(new URL('./src/content/blog/', import.meta.url));
const blogEntries = [];
function collectBlogEntries(directory) {
  let items;
  try {
    items = readdirSync(directory, { withFileTypes: true });
  } catch (error) {
    if (error?.code === 'ENOENT') return;
    throw error;
  }
  for (const item of items) {
    const path = join(directory, item.name);
    if (item.isDirectory()) collectBlogEntries(path);
    else if (item.isFile() && item.name === 'index.md') {
      const source = readFileSync(path, 'utf8');
      const match = source.match(/^---\s*\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/);
      if (!match) throw new Error(`Blog article has no valid frontmatter: ${path}`);
      blogEntries.push(parse(match[1]));
    }
  }
}
collectBlogEntries(blogRoot);

const publicOrigin = 'https://thallyssoares.github.io';
const projectBase = '/semantic-context-engine/';
const canonicalSitemap = sitemap({
  filter(pageUrl) {
    const page = new URL(pageUrl);
    if (page.origin !== publicOrigin || !page.pathname.startsWith(projectBase + 'blog/')) return true;
    const localPath = page.pathname.slice(projectBase.length);
    const match = localPath.match(/^blog\/([^/]+)\/$/);
    if (!match) return true;
    const article = blogEntries.find(entry => entry?.slug === match[1] && entry?.draft === false);
    if (!article?.canonicalUrl) return true;
    const ownCanonical = new URL(`${projectBase}blog/${article.slug}/`, publicOrigin).href;
    return new URL(article.canonicalUrl).href === ownCanonical;
  }
});

export default defineConfig({
  site: publicOrigin,
  base: projectBase,
  output: 'static',
  integrations: [canonicalSitemap, starlight({
    components: { Header: './src/components/DocsHeader.astro' },
    customCss: ['./src/starlight-theme.css'],
    title: 'Semantic Context Engine',
    logo: { src: './src/assets/site-mark.svg' },
    head: [{ tag: 'script', attrs: { src: '/semantic-context-engine/js/open-docs-search.js', defer: true } }],
    sidebar: [{ label: 'Documentation', items: [
      { label: 'Getting started', slug: 'docs/getting-started' },
      { label: 'Core concepts', slug: 'docs/core-concepts' },
      { label: 'Examples', slug: 'docs/examples' },
      { label: 'Practical guides', slug: 'docs/guides' },
      { label: 'Application integration', slug: 'docs/application-integration' },
      { label: 'Python Reference', slug: 'docs/reference', items: [
        { label: 'Engine and configuration', items: [
          { label: 'Reference index', slug: 'docs/reference' },
          { label: 'SemanticEngine', slug: 'docs/reference/semantic-engine' },
          { label: 'SemanticEngine.sync', slug: 'docs/reference/semantic-engine-sync' },
          { label: 'Configuration', slug: 'docs/reference/configuration' }
        ] },
        { label: 'Runtime retrieval', items: [
          { label: 'load_view', slug: 'docs/reference/load-view' },
          { label: 'RuntimeView', slug: 'docs/reference/runtime-view' },
          { label: 'RuntimeView.index', slug: 'docs/reference/runtime-view-index' },
          { label: 'RuntimeView.detail', slug: 'docs/reference/runtime-view-detail' },
          { label: 'RuntimeView.as_tool', slug: 'docs/reference/runtime-view-as-tool' }
        ] },
        { label: 'Storage and registry', items: [
          { label: 'Storage backends', slug: 'docs/reference/storage' },
          { label: 'storage_from_uri', slug: 'docs/reference/storage-from-uri' },
          { label: 'Registry', slug: 'docs/reference/registry' }
        ] },
        { label: 'Sources and models', items: [
          { label: 'DuckDBSource', slug: 'docs/reference/duckdb-source' },
          { label: 'Source capabilities', slug: 'docs/reference/source-capabilities' },
          { label: 'StructuredLLM', slug: 'docs/reference/structured-llm' }
        ] },
        { label: 'Contracts and errors', items: [
          { label: 'Data contracts', slug: 'docs/reference/contracts' },
          { label: 'Errors', slug: 'docs/reference/errors' },
          { label: 'Other exports', slug: 'docs/reference/exports' }
        ] },
        { label: 'CLI', items: [
          { label: 'CLI overview', slug: 'docs/reference/cli' },
          { label: 'semantic sync', slug: 'docs/reference/cli-sync' },
          { label: 'semantic inspect', slug: 'docs/reference/cli-inspect' },
          { label: 'semantic activate', slug: 'docs/reference/cli-activate' },
          { label: 'semantic overrides', slug: 'docs/reference/cli-overrides' }
        ] }
      ] },
      { label: 'Trust and operations', slug: 'docs/trust' }
    ] }]
  })]
});
