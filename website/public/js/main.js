const controls = document.querySelector('.example-controls');
const tabs = [...document.querySelectorAll('[role="tab"]')];
const panels = [document.querySelector('#code-panel'), document.querySelector('#result-panel')];
function selectTab(index, focus = false) {
  tabs.forEach((tab, i) => { tab.setAttribute('aria-selected', String(i === index)); tab.tabIndex = i === index ? 0 : -1; panels[i].hidden = i !== index; });
  if (focus) tabs[index].focus();
}

const searchForm = document.querySelector('#page-search');
const searchInput = document.querySelector('#search-input');
const searchResults = document.querySelector('#search-results');
if (searchForm && searchInput && searchResults) {
  searchForm.hidden = false;
  searchForm.addEventListener('submit', event => {
    event.preventDefault();
    const query = searchInput.value.trim().toLocaleLowerCase();
    searchResults.replaceChildren();
    if (!query) { searchResults.textContent = 'Enter a search term.'; return; }
    const matches = [...document.querySelectorAll('main section[id], section#documentation')].filter(section => section.textContent.toLocaleLowerCase().includes(query));
    const guideMatches = (window.sceGuideIndex || []).filter(section => section.text.toLocaleLowerCase().includes(query));
    const currentPath = window.location.pathname.replace(/index\.html$/, '').replace(/\/?$/, '/');
    const pageMatches = (window.scePagesIndex || []).filter(page => page.url !== currentPath && page.text.toLocaleLowerCase().includes(query));
    if (!matches.length && !guideMatches.length && !pageMatches.length) { searchResults.textContent = 'No matching sections.'; return; }
    const list = document.createElement('ul');
    matches.forEach(section => { const li = document.createElement('li'); const a = document.createElement('a'); a.href = '#' + section.id; a.textContent = section.querySelector('h1,h2')?.textContent || section.id; li.append(a); list.append(li); });
    guideMatches.forEach(section => { const li = document.createElement('li'); const a = document.createElement('a'); a.href = section.url; a.textContent = 'Guide: ' + section.title; li.append(a); list.append(li); });
    pageMatches.forEach(page => { const li = document.createElement('li'); const a = document.createElement('a'); a.href = page.url; a.textContent = page.title; li.append(a); list.append(li); });
    searchResults.append(list);
  });
}
if (controls && tabs.length === 2 && panels.every(Boolean)) {
  controls.hidden = false;
  panels.forEach((panel, i) => { panel.setAttribute('role', 'tabpanel'); panel.setAttribute('aria-labelledby', tabs[i].id); });
  selectTab(0);
  tabs.forEach((tab, i) => {
    tab.addEventListener('click', () => selectTab(i));
    tab.addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = (i + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') next = (i + tabs.length - 1) % tabs.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = tabs.length - 1;
      else return;
      event.preventDefault(); selectTab(next, true);
    });
  });
  document.querySelector('#copy-code').addEventListener('click', async () => {
    const status = document.querySelector('#copy-status');
    try { await navigator.clipboard.writeText(document.querySelector('#example-code').textContent); status.textContent = 'Code copied.'; }
    catch { status.textContent = 'Copy unavailable. Select the code and copy it manually.'; }
  });
}

// Synthetic evidence animation on viewport enter (MOTION.md)
document.addEventListener('DOMContentLoaded', function() {
  const evidenceSection = document.querySelector('.synthetic-evidence');
  if (!evidenceSection) return;
  if (typeof window.IntersectionObserver !== 'function') return;
  
  const evidenceTitle = evidenceSection.querySelector('h3');
  if (!evidenceTitle) return;
  
  // Intersection Observer for enter animation
  const observer = new IntersectionObserver(function(entries) {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        evidenceSection.classList.add('in-view');
        // Unobserve after animation plays once
        observer.unobserve(evidenceSection);
      }
    });
  }, { threshold: 0.1 });
  
  observer.observe(evidenceSection);
});
