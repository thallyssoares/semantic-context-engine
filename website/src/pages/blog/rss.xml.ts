import { publishedArticles } from '../../lib/blog';

const root = 'https://thallyssoares.github.io/semantic-context-engine/blog/';
const escapeXml = (value: unknown) => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' })[c]!);

export async function GET() {
  const entries = await publishedArticles();
  const items = entries.map(({ data }) => {
    const url = new URL(`${data.slug}/`, root).href;
    return `<item><title>${escapeXml(data.title)}</title><link>${escapeXml(url)}</link><guid>${escapeXml(url)}</guid><description>${escapeXml(data.description)}</description><pubDate>${new Date(`${data.publicationDate}T00:00:00Z`).toUTCString()}</pubDate></item>`;
  }).join('');
  return new Response(`<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>SCE Engineering Blog</title><link>${root}</link><description>Articles on semantic context, analytical AI, and reproducible engineering.</description>${items}</channel></rss>`, { headers: { 'Content-Type': 'application/rss+xml; charset=utf-8' } });
}
