import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

export default defineConfig({
  site: 'https://thallyssoares.github.io',
  base: '/semantic-context-engine/',
  output: 'static',
  integrations: [starlight({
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
