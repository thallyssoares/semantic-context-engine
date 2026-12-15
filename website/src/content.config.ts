import { defineCollection, z } from 'astro:content';
import { blogLoader } from './loaders/blog-loader';
import { docsLoader } from '@astrojs/starlight/loaders';
import { docsSchema } from '@astrojs/starlight/schema';
import { authors } from './data/blog-authors';

// Docs collection - preserved exactly as existing
export const docs = defineCollection({
  loader: docsLoader(),
  schema: docsSchema()
});

// Known author slugs per specification
const knownAuthorSlugs = z.string().refine(slug => Object.hasOwn(authors, slug), 'Unknown author');

// Known categories per specification
const knownCategories = ['engineering', 'research-experiments', 'tutorials-use-cases', 'project-updates'];

// Blog collection - native Astro content collection
// Content files: website/src/content/blog/**/index.md
// Safe draft default: true (invented content excluded from public branch)
export const blog = defineCollection({
  loader: blogLoader(),
  schema: z.object({
    title: z.string().trim().min(1),
    description: z.string().trim().min(1),
    slug: z.string().regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/).refine(value => !['category', 'tag', 'tags', 'rss', 'rss.xml', 'index'].includes(value), 'Reserved blog slug'),
    author: knownAuthorSlugs,
    category: z.enum(knownCategories).optional(),
    tags: z.array(z.string().trim().min(1).regex(/^[a-z0-9]+(?:-[a-z0-9]+)*$/)).default([]),
    draft: z.boolean().default(true),
    publicationDate: z.string().date().optional(),
    updated: z.string().date().optional(),
    canonicalUrl: z.string().url().refine(value => {
      try { const url = new URL(value); return url.protocol === 'https:' && !url.username && !url.password && !url.hash && !url.search; }
      catch { return false; }
    }, 'Canonical URL must be HTTPS without credentials, query, or fragment').optional(),
    cover: z.string().optional(),
    coverAlt: z.string().optional(),
    coverCaption: z.string().trim().min(1).optional(),
    featured: z.boolean().default(false),
  }).superRefine((entry, ctx) => {
    if (!entry.draft && !entry.category) {
      ctx.addIssue({ code: 'custom', path: ['category'], message: 'Published articles require a category' });
    }
    if (!entry.draft && entry.tags.length === 0) {
      ctx.addIssue({ code: 'custom', path: ['tags'], message: 'Published articles require tags' });
    }
    if (new Set(entry.tags).size !== entry.tags.length) {
      ctx.addIssue({ code: 'custom', path: ['tags'], message: 'Tags must be unique' });
    }
    if (!entry.draft && (!entry.cover || !entry.cover.trim())) {
      ctx.addIssue({ code: 'custom', path: ['cover'], message: 'Published articles require a cover' });
    }
    if (!entry.draft && (!entry.coverAlt || !entry.coverAlt.trim())) {
      ctx.addIssue({ code: 'custom', path: ['coverAlt'], message: 'Published articles require meaningful cover alt text' });
    }
    if (!entry.draft && !entry.publicationDate) {
      ctx.addIssue({ code: 'custom', path: ['publicationDate'], message: 'Published articles require a publication date' });
    }
    if (!entry.draft && entry.publicationDate && entry.publicationDate > new Date().toISOString().slice(0, 10)) {
      ctx.addIssue({ code: 'custom', path: ['publicationDate'], message: 'Publication date cannot be in the future' });
    }
    if (entry.updated && entry.publicationDate && entry.updated < entry.publicationDate) {
      ctx.addIssue({ code: 'custom', path: ['updated'], message: 'Updated date cannot precede publication date' });
    }
  }),
});

// Export both collections for Astro to use
export const collections = {
  docs,
  blog
};
