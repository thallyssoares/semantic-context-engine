import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// Paths are resolved from the script location using import.meta.url.
// From website/scripts, go up two levels to website root, then into docs/consumer-guide.md
// The source is in the repository documentation directory.
const GUIDE_SOURCE = path.resolve(__dirname, '..', '..', 'docs', 'consumer-guide.md');
const OUTPUT_PATH = path.resolve(__dirname, '..', 'src', 'content', 'docs', 'docs', 'consumer-guide-index.md');
const PUBLIC_CHANGELOG_URL = 'https://raw.githubusercontent.com/thallyssoares/semantic-context-engine/main/CHANGELOG.md';

// Read the canonical guide source from the repository checkout
if (!fs.existsSync(GUIDE_SOURCE)) {
  console.error('Guide source not found at: ' + GUIDE_SOURCE);
  console.error('Expected: docs/consumer-guide.md in the checkout root');
  process.exit(1);
}
const guideContent = fs.readFileSync(GUIDE_SOURCE, 'utf-8');

// Generate frontmatter matching other docs pages
const frontmatter = '---\ntitle: Consumer Guide\n---\n';

// Split into lines and process
const lines = guideContent.split('\n');

// Find and strip the leading "# Semantic Context Engine" heading
// (it's duplicate with the frontmatter title)
let bodyLines = lines;
let headingStripped = false;
if (lines.length > 0 && lines[0].trim() === '# Semantic Context Engine') {
  bodyLines = lines.slice(1); // remove the first heading line
  headingStripped = true;
}

// Join the body back
const guideBody = bodyLines.join('\n');

// Fix the CHANGELOG link: replace relative ../CHANGELOG.md with the GitHub blob URL
// The original link is: [CHANGELOG.md](../CHANGELOG.md)
// Replace with the raw GitHub blob URL
const fixedBody = guideBody.replace(
  /\[CHANGELOG\.md\]\(\.\.\/CHANGELOG\.md\)/g,
  '[CHANGELOG.md](' + PUBLIC_CHANGELOG_URL + ')'
);

// Combine frontmatter with fixed body
const fullContent = frontmatter + fixedBody;

// Ensure output directory exists
const outputDir = path.dirname(OUTPUT_PATH);
if (!fs.existsSync(outputDir)) {
  fs.mkdirSync(outputDir, { recursive: true });
}

// Write the generated page
fs.writeFileSync(OUTPUT_PATH, fullContent);
console.log('Generated consumer-guide-index.md with ' + fullContent.length + ' chars');
console.log('Heading stripped: ' + headingStripped);
console.log('CHANGELOG link fixed to GitHub raw blob URL');
