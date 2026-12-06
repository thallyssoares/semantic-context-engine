const controls = document.querySelector('.example-controls');
const tabs = [...document.querySelectorAll('[role="tab"]')];
const panels = [document.querySelector('#code-panel'), document.querySelector('#result-panel')];
function selectTab(index, focus = false) {
  tabs.forEach((tab, i) => { tab.setAttribute('aria-selected', String(i === index)); tab.tabIndex = i === index ? 0 : -1; panels[i].hidden = i !== index; });
  if (focus) tabs[index].focus();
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
