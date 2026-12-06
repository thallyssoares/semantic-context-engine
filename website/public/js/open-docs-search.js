// Open Starlight search only after the visitor followed the homepage search link.
if (new URLSearchParams(location.search).get('open-search') === '1') {
  const start = () => {
    const button = document.querySelector('site-search button[data-open-modal]');
    if (!button) return;
    let observer;
    let timeout;
    const openWhenReady = () => {
      if (button.disabled) return;
      observer?.disconnect();
      clearTimeout(timeout);
      const url = new URL(location.href);
      url.searchParams.delete('open-search');
      history.replaceState(history.state, '', url);
      button.click();
    };
    observer = new MutationObserver(openWhenReady);
    observer.observe(button, { attributes: true, attributeFilter: ['disabled'] });
    timeout = setTimeout(() => observer.disconnect(), 5000);
    openWhenReady();
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
}
