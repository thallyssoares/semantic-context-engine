# Editorial workflow

This folder contains the reusable article template and publishing notes. Drafts belong in the private editorial workspace or in the content collection with `draft: true`; only explicitly published articles are emitted by the website build. Do not put draft-only images in `public/`, because that directory is copied into the site output.

## Create an article

1. Copy `article-template.md` to a new article directory under `src/content/blog/<category>/` (or the equivalent collection layout) and name it `index.md`.
2. Keep `draft: true` while writing and reviewing. Use a unique lowercase kebab-case `slug`, an author ID from `src/data/blog-authors.ts`, one of the category slugs below, and useful normalized tags.
3. Put the cover and inline images next to the article Markdown file. Use relative paths, descriptive alt text, and a caption when it helps explain a figure.
4. Before publication, set `draft: false`, add the real publication date, cover, meaningful alt text, and confirm every link and image. Never invent publication dates or credentials.
5. Run the website build and draft-isolation checks. Confirm the article renders as static HTML, including with JavaScript disabled, and that drafts and their assets are absent from all public output.

Supported category slugs: `engineering`, `research-experiments`, `tutorials-use-cases`, `project-updates`.

## Article detail

The page derives breadcrumbs, author attribution, category, tags, dates, and a deterministic read-time estimate from frontmatter. The table of contents is generated from Markdown H2/H3 headings when there are at least four; heading IDs come from Astro's Markdown renderer. Related links only point to published articles with a matching category or tag. The page links to the SCE documentation and repository. Sharing uses ordinary LinkedIn/X links and a small clipboard button; there are no social SDKs or tracking scripts.

For useful structure, start the Markdown body with H2 headings (the frontmatter title supplies the sole H1). Use normal Markdown for lists, links, quotes, tables, and code fences. Keep canonical URLs at the article URL unless this is a legitimate reprint; a noncanonical reprint is excluded from sitemap indexing according to the site discovery rules.

## Review checklist

- Confirm the title, description, author, dates, category, tags, and cover alt are accurate.
- Open every internal documentation link and check every relative image path.
- Check the static build at narrow and desktop widths, in light and dark themes, and with JavaScript disabled.
- Ensure no unpublished text, unique draft marker, or draft asset appears in `dist/`, RSS, sitemap, or search data.
- Review the published HTML metadata and structured data against the visible article.
