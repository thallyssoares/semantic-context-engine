import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

export default defineConfig({
  site: 'https://thallyssoares.github.io',
  base: '/semantic-context-engine/',
  output: 'static',
  integrations: [starlight({
    customCss: ['./src/starlight-theme.css'],
    title: 'Semantic Context Engine · 0.3.0a1',
    head: [{ tag: 'script', attrs: { src: '/semantic-context-engine/js/open-docs-search.js', defer: true } }],
    sidebar: [{ label: 'Documentation', items: [
      { label: 'Getting started', slug: 'docs/getting-started' },
      { label: 'Core concepts', slug: 'docs/core-concepts' },
      { label: 'Practical guides', slug: 'docs/guides' },
      { label: 'Application integration', slug: 'docs/application-integration' },
      { label: 'API reference', slug: 'docs/reference' },
      { label: 'Trust and operations', slug: 'docs/trust' }
    ] }]
  })]
});
