// Reads the posting on the page you are looking at. Loaded on LinkedIn by the manifest, and injected
// into any other page only when the toolbar button is clicked. Plain function declarations, because
// a second injection into the same page must not throw on a redeclared const.

function aligncvLinkedInJobId() {
  if (location.hostname !== 'www.linkedin.com') return null;
  return new URLSearchParams(location.search).get('currentJobId')
      || (location.pathname.match(/^\/jobs\/view\/(\d+)/) || [])[1] || null;
}

function aligncvReadPosting() {
  const read = el => ((el && el.innerText) || '').trim();
  // What you highlighted wins, as in the bookmarklet.
  let text = String(getSelection() || '').trim();
  if (text.length <= 200) text = '';
  // LinkedIn's detail panel, title and company first so the company/role reader sees them. The
  // list beside it and the sidebar are other companies' jobs, which must not reach the prompt.
  const id = aligncvLinkedInJobId();
  if (!text && id) {
    const details = document.querySelector('#job-details, .jobs-description__content');
    if (details) {
      text = ['.job-details-jobs-unified-top-card__job-title',
              '.job-details-jobs-unified-top-card__company-name']
        .map(s => read(document.querySelector(s))).filter(Boolean)
        .concat(read(details)).join('\n\n');
    }
  }
  // Anything else, or LinkedIn renamed its classes: the page's main content.
  if (!text) text = read(document.querySelector('main, article, [role=main]') || document.body);
  return {
    text: text.slice(0, 20000),
    // A search or collection page carries the job in ?currentJobId; keep a link that stays put.
    url: id ? `https://www.linkedin.com/jobs/view/${id}/` : location.href,
  };
}
