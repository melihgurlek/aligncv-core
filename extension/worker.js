// Runs only for a click or a message, and the browser unloads it in between. It never talks to the
// server: the posting rides in the fragment of the tab it opens, which the server never sees.
const APP = 'http://127.0.0.1:8000';

function openInApp({ text, url }) {
  return chrome.tabs.create({ url: `${APP}/#capture=${encodeURIComponent(JSON.stringify({ text, url }))}` });
}

// The toolbar button: read whatever page is open. activeTab grants this tab for this click only.
async function capture(tab) {
  const target = { tabId: tab.id };
  await chrome.scripting.executeScript({ target, files: ['capture.js'] });
  const [{ result }] = await chrome.scripting.executeScript({ target, func: () => aligncvReadPosting() });
  return openInApp(result);
}

chrome.action.onClicked.addListener(tab => capture(tab).catch(e => console.warn('AlignCV:', e.message)));
chrome.runtime.onMessage.addListener(m => { if (m && m.type === 'aligncv-capture') openInApp(m); });
