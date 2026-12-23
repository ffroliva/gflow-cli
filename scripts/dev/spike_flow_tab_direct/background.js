// Spike only. Answers: can a hidden Flow tab mint a reCAPTCHA Enterprise token in-page and
// send Flow's own ogiZ0b text-to-image call with the page's cookies, with no click?
// The frame mirrors gflow's measured build_ogiz0b_body (src/gflow_cli/api/transports/frame_builder.py).
const PROMPT = 'A single red ceramic teapot on a plain white table, soft daylight';

async function target() {
  const tabs = await chrome.tabs.query({ url: 'https://flow.google.com/project/*' });
  const hidden = tabs.filter((t) => !t.active);
  return { tab: hidden[0] || null, total: tabs.length, hidden: hidden.length };
}

// Runs in the page's MAIN world, so grecaptcha and WIZ_global_data are the page's own.
async function pageRun(send, prompt) {
  const out = { vis: document.visibilityState, focus: document.hasFocus(), at0: Date.now() };
  const g = window.WIZ_global_data || {};
  const at = g.SNlM0e, bl = g.cfb2h, fsid = g.FdrFJe;
  const projectId = (location.pathname.match(/\/project\/([0-9a-f-]{36})/i) || [])[1];
  let key = null;
  for (const s of document.querySelectorAll('script[src*="recaptcha/enterprise.js"]')) {
    const m = (s.getAttribute('src') || '').match(/[?&]render=([^&]+)/);
    if (m) { key = m[1]; break; }
  }
  out.have = { at: !!at, bl: !!bl, fsid: !!fsid, project: !!projectId, siteKey: !!key,
    grecaptcha: !!(window.grecaptcha && grecaptcha.enterprise) };
  if (!Object.values(out.have).every(Boolean)) { out.stop = 'missing_page_state'; return out; }
  const m0 = Date.now();
  let token;
  try {
    token = await Promise.race([
      new Promise((res, rej) => grecaptcha.enterprise.ready(() =>
        grecaptcha.enterprise.execute(key, { action: 'IMAGE_GENERATION' }).then(res, rej))),
      new Promise((_, rej) => setTimeout(() => rej(new Error('mint timeout 30s')), 30000)),
    ]);
  } catch (e) { out.mintError = String(e && e.message || e); return out; }
  out.mintMs = Date.now() - m0;
  out.tokenLen = token ? token.length : 0;
  out.visAfterMint = document.visibilityState;
  if (!send || !token) return out;
  const ctx = [null, 22, null, null, null, projectId, null, null, null, null, [token, 1]];
  const seed = 1 + Math.floor(Math.random() * (2 ** 31 - 2));
  // 2 = portrait 9:16; BELUGA = the wire name of the default model (Nano Banana 2).
  const entry = [null, null, null, seed, 2, 'BELUGA', null, ctx.slice(), [[[prompt]]], null, null, null];
  const inner = [null, [entry], 1, ctx, [crypto.randomUUID().toUpperCase()]];
  const fReq = JSON.stringify([[['ogiZ0b', JSON.stringify(inner), null, 'generic']]]);
  const q = new URLSearchParams({ rpcids: 'ogiZ0b', 'source-path': '/project/' + projectId,
    bl, 'f.sid': fsid, hl: 'en', _reqid: String(1000 + Math.floor(Math.random() * 9000)), rt: 'c' });
  const p0 = Date.now();
  try {
    const r = await fetch('/_/AiSandboxAngularFrontend/data/batchexecute?' + q, {
      method: 'POST', credentials: 'include',
      headers: { 'content-type': 'application/x-www-form-urlencoded;charset=UTF-8', 'x-same-domain': '1' },
      body: new URLSearchParams({ 'f.req': fReq, at }).toString(),
    });
    out.status = r.status;
    out.reply = await r.text();
  } catch (e) { out.postError = String(e && e.message || e); }
  out.postMs = Date.now() - p0;
  out.visAtEnd = document.visibilityState;
  out.focusAtEnd = document.hasFocus();
  return out;
}

async function run(send) {
  const { tab, total, hidden } = await target();
  const rec = { send, total, hidden, startedAt: new Date().toISOString() };
  if (!tab) rec.stop = 'no_hidden_flow_tab';
  else {
    if (send) {
      const { sent } = await chrome.storage.local.get('sent');
      if (sent) { rec.stop = 'already_sent_once'; return save(rec); }
      await chrome.storage.local.set({ sent: rec.startedAt }); // one send per install, ever
    }
    rec.tabActiveBefore = tab.active;
    const [res] = await chrome.scripting.executeScript({
      target: { tabId: tab.id }, world: 'MAIN', func: pageRun, args: [send, PROMPT],
    });
    rec.page = res && res.result;
    rec.tabActiveAfter = (await chrome.tabs.get(tab.id)).active;
  }
  return save(rec);
}

function save(rec) {
  const url = 'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(rec, null, 1));
  const name = `gflow-spike/flow-tab-direct-${rec.send ? 'send' : 'probe'}-${Date.now()}.json`;
  return chrome.downloads.download({ url, filename: name, saveAs: false });
}

chrome.runtime.onMessage.addListener((msg, _s, reply) => {
  if (msg.type === 'tabs') {
    target().then(({ tab, total, hidden }) => reply({ text: tab
      ? `Tab Flow: ${total}, đang ẩn: ${hidden}. Sẽ dùng tab #${tab.id} (ẩn).`
      : `Không có tab Flow dự án nào đang ẩn (tổng ${total}). Hãy để tab Flow ở nền.` }));
    return true;
  }
  if (msg.type === 'run') run(msg.send);
  if (msg.type === 'download') {
    // chrome.downloads carries the profile's Google cookies, which the /asb/ redirect requires.
    chrome.downloads.download({ url: msg.url, filename: `gflow-spike/flow-tab-direct-${Date.now()}.jpg` })
      .then((id) => reply('Đã tải, download #' + id), (e) => reply('Lỗi: ' + e.message));
    return true;
  }
});
