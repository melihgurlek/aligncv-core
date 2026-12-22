// One button on LinkedIn job pages. It reads the panel only when clicked, so nothing watches the page
// while you browse. LinkedIn changes jobs without a page load; the Navigation API says when.
(function () {
  if (document.getElementById('aligncv-capture')) return;
  const b = document.createElement('button');
  b.id = 'aligncv-capture';
  b.type = 'button';
  b.textContent = 'Open in AlignCV';
  // Bottom left: LinkedIn's messaging tray owns the bottom right.
  b.style.cssText = 'position:fixed;left:20px;bottom:20px;z-index:2147483647;padding:10px 16px;' +
    'border:0;border-radius:6px;background:#1E293B;color:#fff;font:600 14px/1 system-ui,sans-serif;' +
    'cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.25)';
  b.onclick = () => chrome.runtime.sendMessage({ type: 'aligncv-capture', ...aligncvReadPosting() });
  const sync = () => { b.style.display = aligncvLinkedInJobId() ? '' : 'none'; };
  sync();
  document.body.append(b);
  if (window.navigation) navigation.addEventListener('currententrychange', sync);
})();
