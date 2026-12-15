import { getCollection, type CollectionEntry } from 'astro:content';

export const categories = [
  { slug: 'engineering', label: 'Engineering' },
  { slug: 'research-experiments', label: 'Research & Experiments' },
  { slug: 'tutorials-use-cases', label: 'Tutorials & Use Cases' },
  { slug: 'project-updates', label: 'Project Updates' },
] as const;

export async function publishedArticles() {
  const entries = await getCollection('blog', entry => entry.data.draft === false);
  return entries.sort((a, b) => (b.data.publicationDate ?? '').localeCompare(a.data.publicationDate ?? '') || a.data.slug.localeCompare(b.data.slug));
}

export function readingTime(body: string): number {
  const cleaned = body
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`[^`]*`/g, ' ')
  const words = cleaned.match(/[\p{L}\p{N}]+/gu)?.length ?? 0
  return Math.max(1, Math.ceil(words / 220))
}

export function relatedArticles(current: CollectionEntry<'blog'>, entries: CollectionEntry<'blog'>[]) {
  return entries.filter(entry => entry.data.slug !== current.data.slug)
    .map(entry => ({ entry, score: Number(entry.data.category === current.data.category) + entry.data.tags.filter(tag => current.data.tags.includes(tag)).length }))
    .filter(item => item.score > 0)
    .sort((a, b) => b.score - a.score || (b.entry.data.publicationDate ?? '').localeCompare(a.entry.data.publicationDate ?? '') || a.entry.data.slug.localeCompare(b.entry.data.slug))
    .slice(0, 3).map(item => item.entry);
}
