'use strict';
const $ = s => document.querySelector(s);
const inr = n => n == null ? 'N/A' : '₹' + Math.round(n).toLocaleString('en-IN');
const pct = n => n == null ? 'N/A' : (+n).toFixed(1) + '%';
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ago = iso => { const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  return s < 60 ? 'just now' : s < 3600 ? Math.floor(s / 60) + 'm ago' : s < 86400 ? Math.floor(s / 3600) + 'h ago' : Math.floor(s / 86400) + 'd ago'; };
const time = iso => new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });

const STAGE = {
  needs_review: ['Needs review', 'amber'], waiting: ['Waiting on borrower', 'blue'],
  auto_approved: ['Auto-approved', 'green'], auto_rejected: ['Auto-rejected', 'red'],
  manager_approved: ['Approved', 'green'], manager_rejected: ['Rejected', 'red'],
};
const TILES = [
  ['applied', 'Applied', '', 'all'], ['in_process', 'In process', 'blue', 'waiting'],
  ['auto_approved', 'Auto-approved', 'green', 'auto_approved'], ['auto_rejected', 'Auto-rejected', 'red', 'auto_rejected'],
  ['needs_review', 'Needs review', 'amber', 'needs_review'], ['manager_approved', 'You approved', 'green', 'manager_approved'],
  ['manager_rejected', 'You rejected', 'red', 'manager_rejected'],
];
const TABS = [['all', 'All'], ['needs_review', 'Needs review'], ['auto_approved', 'Auto-approved'], ['rejected', 'Rejected'], ['waiting', 'Waiting on borrower']];
const OCC = { salaried: 'Salaried', self_employed: 'Self-employed', business: 'Business owner', other: 'Other' };

const st = { resume: { note: '', reference: '', err: '', busy: false }, token: '', demo: false, dash: null, filter: 'all', open: null, detail: null, panel: null, options: null, pick: 0, busy: false, timer: null };
let detailRequest = 0, dashboardRequest = 0, sessionRefresh = null, query = '';

async function api(path, opt = {}, retry = true) {
  const res = await fetch(path, { method: opt.method || 'GET', cache: 'no-store',
    headers: { Accept: 'application/json', Authorization: 'Bearer ' + st.token, ...(opt.body ? { 'Content-Type': 'application/json' } : {}) },
    body: opt.body ? JSON.stringify(opt.body) : undefined });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && st.demo && retry) {
    sessionRefresh = sessionRefresh || fetch('/demo/session', { cache: 'no-store' }).then(async response => {
      const session = await response.json();
      if (!response.ok || session.mode !== 'SYNTHETIC_DEMO' || !session.token) throw new Error('Demo session unavailable');
      st.token = session.token;
    }).finally(() => { sessionRefresh = null; });
    await sessionRefresh;
    return api(path, opt, false);
  }
  if (res.status === 401 || res.status === 403) { signOut(); throw new Error('Sign in again'); }
  if (!res.ok) { let d = data.detail; if (Array.isArray(d)) d = (d[0]?.msg || '').replace(/^Value error, /, ''); throw new Error(d || 'Request failed'); }
  return data;
}
// Redraw only when the markup changes, so polling never swaps elements under the cursor.
function put(el, html) { if (el._html !== html) { el.innerHTML = html; el._html = html; } }
function toast(text, bad) {
  const t = document.createElement('div'); t.className = 'toast' + (bad ? ' bad' : ''); t.textContent = text;
  document.body.appendChild(t); setTimeout(() => t.remove(), 3500);
}

/* ── Session ────────────────────────────────────────────────────────── */
function signOut() { st.token = ''; clearInterval(st.timer); $('#main').classList.add('hidden'); closeDrawer(); $('#signin').classList.remove('hidden'); }
async function start() {
  $('#signin').classList.add('hidden'); $('#main').classList.remove('hidden');
  await loadDash(); clearInterval(st.timer);
  st.timer = setInterval(async () => { await loadDash(true); if (st.open && !st.panel && !st.busy) loadDetail(st.open, true); }, 5000);
}

/* ── Dashboard ──────────────────────────────────────────────────────── */
async function loadDash(quiet) {
  const request = ++dashboardRequest;
  try { const dash = await api('/api/v1/manager/dashboard'); if (request !== dashboardRequest) return; st.dash = dash; $('#live').classList.remove('off'); renderDash(); }
  catch (e) { $('#live').classList.add('off'); if (!quiet) toast(e.message, true); }
}

function matches(row) {
  if (query && !`${row.name} ${row.application_id} ${row.reason}`.toLowerCase().includes(query)) return false;
  if (st.filter === 'all') return true;
  if (st.filter === 'rejected') return row.stage.endsWith('rejected');
  return row.stage === st.filter;
}

function renderDash(force) {
  const d = st.dash, c = d.counts, mh = d.model_health;
  const hb = $('#health');
  hb.className = 'badge ' + ({ RUNNING: '', PAUSED: 'amber', NOT_CONFIGURED: 'grey' }[mh.status] || 'grey');
  hb.textContent = { RUNNING: 'Automation running', PAUSED: 'Automation paused', NOT_CONFIGURED: 'Monitoring off' }[mh.status];

  put($('#tiles'), TILES.map(([k, l, cls, f]) =>
    `<button class="tile ${cls} ${st.filter === f && f !== 'all' ? 'on' : ''}" data-filter="${f}"><small>${l}</small><b>${c[k]}</b></button>`).join(''));

  const bars = (items, color, empty) => items.length ? items.map(r => {
    const max = Math.max(...items.map(i => i.count));
    return `<div class="bar"><span>${esc(r.label)}</span><b>${r.count}</b><div class="track"><div class="fill" style="width:${r.count / max * 100}%;background:${color}"></div></div></div>`;
  }).join('') : `<p class="muted" style="margin:0;font-size:14px">${empty}</p>`;
  put($('#reasons'), `
    <div class="card"><h3>Why rejected</h3>${bars(d.rejection_reasons, 'var(--red)', 'No rejections')}</div>
    <div class="card"><h3>Why in review</h3>${bars(d.review_reasons, '#d29a2f', 'Nothing to review')}</div>`);

  const paused = $('#paused');
  if (mh.status !== 'PAUSED') st.resume.err = '';
  if (mh.status === 'PAUSED') {
    const keep = !force && paused.querySelector('form') && document.activeElement && paused.contains(document.activeElement);
    if (!keep) put(paused, `
      <h3>Automation paused. The risk model needs a check.</h3>
      <ul>${mh.alerts.map(a => `<li>${esc(a.title)} <span class="muted">· ${esc(a.metric)}</span></li>`).join('')}</ul>
      <div class="muted" style="font-size:14px">${mh.held} application${mh.held === 1 ? '' : 's'} held for review</div>
      <form id="resolve" onsubmit="return false">
        <label class="field"><span>What was checked</span><input type="text" name="note" maxlength="2000"
          placeholder="e.g. Checked the data feed and recent applications" value="${esc(st.resume.note)}"></label>
        <label class="field"><span>Reference</span><input type="text" name="reference" maxlength="512"
          placeholder="Ticket or report ID" value="${esc(st.resume.reference)}"></label>
        <button class="btn" data-act="resolve" ${st.resume.busy ? 'disabled' : ''}>${st.resume.busy ? '<span class="spin"></span>' : 'Resume'}</button>
      </form>
      <div class="err" style="margin-top:8px">${esc(st.resume.err)}</div>`);
    paused.classList.remove('hidden');
  } else if (mh.held > 0) {
    put(paused, `<div class="row"><h3 style="flex:1">${mh.held} application${mh.held === 1 ? '' : 's'} held by an earlier model check</h3>
      <button class="btn" data-act="recheck">Re-check now</button></div>`);
    paused.classList.remove('hidden');
  } else paused.classList.add('hidden');

  const counts = { all: d.applications.length, needs_review: c.needs_review, auto_approved: c.auto_approved,
    rejected: c.auto_rejected + c.manager_rejected, waiting: c.in_process };
  put($('#tabs'), TABS.map(([k, l]) => `<button data-filter="${k}" class="${st.filter === k ? 'on' : ''}">${l}<em>${counts[k]}</em></button>`).join(''));
  const rows = d.applications.filter(matches);
  put($('#rows'), rows.length ? rows.map(r => {
    const [label, color] = STAGE[r.stage];
    return `<button type="button" class="rowi" data-open="${esc(r.application_id)}">
      <span class="dot ${color} ${r.stage === 'needs_review' ? 'live' : ''}" title="${label}"></span>
      <span><b>${esc(r.name)}</b><div class="id">${esc(r.application_id)}</div></span>
      <span class="num hide-s">${inr(r.amount_inr)} <span class="muted">· ${r.tenure_months}m</span></span>
      <span class="hide-s"><span class="badge ${color}">${label}</span></span>
      <span class="muted hide-s" style="font-size:14px">${esc(r.reason)}</span>
      <span class="when">${ago(r.updated_at)}</span></button>`;
  }).join('') : '<div class="empty">No applications</div>');
}

/* ── Detail drawer ──────────────────────────────────────────────────── */
async function loadDetail(id, quiet) {
  const request = ++detailRequest;
  try { const detail = await api('/api/v1/manager/applications/' + encodeURIComponent(id)); if (request !== detailRequest || st.open !== id || (quiet && st.panel)) return; st.detail = detail; renderDetail(); }
  catch (e) { if (!quiet) toast(e.message, true); }
}
function openDrawer(id) {
  st.open = id; st.panel = null; st.options = null; st.detail = null;
  $('#drawer').classList.remove('hidden'); $('#shade').classList.remove('hidden');
  put($('#drawer'), '<div class="dbody muted">Loading…</div>'); loadDetail(id);
}
function closeDrawer() { detailRequest++; st.open = null; st.detail = null; st.panel = null; $('#drawer').classList.add('hidden'); $('#shade').classList.add('hidden'); }

function renderDetail() {
  const d = st.detail; if (!d || !st.open || d.application_id !== st.open) return;
  const [label, color] = STAGE[d.stage], n = d.numbers, a = d.applicant;
  const risk = n.default_probability == null ? 'N/A' : `${pct(n.default_probability * 100)} <span class="muted">/ limit ${pct(n.pd_limit * 100)}</span>`;
  let actions = '';
  if (d.can_decide) {
    actions = `<div class="card"><h3>Decision</h3>
      <p style="margin:0 0 10px"><b>${esc(d.reason)}</b></p>
      ${guide(d.guidance)}
      <div class="acts">
        <button class="btn" data-panel="approve" ${d.can_approve ? '' : 'disabled title="All required checks must pass before approval"'}>Approve</button><button class="btn red" data-panel="reject">Reject</button>
        ${d.can_contact ? `<button class="btn ghost" data-panel="ask">Ask borrower</button><button class="btn ghost" data-panel="offer">Offer new terms</button>` : ''}
      </div>${panel(d)}</div>`;
  }
  const status = [];
  if (d.message && d.stage === 'waiting') status.push(`<div class="info"><b>Asked:</b> ${esc(d.message)}</div>`);
  if (d.offer) status.push(`<div class="info"><b>Offer ${esc(d.offer.status.toLowerCase())}:</b> ${inr(d.offer.amount_inr)} · ${d.offer.tenure_months} months · EMI ${inr(d.offer.monthly_emi_inr)}</div>`);
  put($('#drawer'), `
    <div class="dhead"><div style="flex:1"><h2>${esc(a.name)}</h2><div class="muted" style="font-size:13px">${esc(d.application_id)}</div>
      <div style="margin-top:8px"><span class="badge ${color}">${label}</span></div></div><button class="x" data-act="close" aria-label="Close">×</button></div>
    <div class="dbody">
      ${status.length ? `<div class="stack" style="margin-bottom:14px">${status.join('')}</div>` : ''}
      ${actions}
      <div class="card"><h3>Key numbers</h3><div class="nums">
        <div><small>Amount</small><b>${inr(n.requested_amount_inr)}</b></div><div><small>Tenure</small><b>${n.tenure_months ? n.tenure_months + ' months' : 'N/A'}</b></div>
        <div><small>EMI</small><b>${inr(n.monthly_emi_inr)}</b></div><div><small>Income</small><b>${inr(n.monthly_income_inr)}</b></div>
        <div><small>Existing EMIs</small><b>${inr(n.existing_monthly_obligations_inr)}</b></div><div><small>Living expenses</small><b>${inr(n.essential_monthly_expenses_inr)}</b></div>
        <div><small>FOIR</small><b>${pct(n.foir_pct)}</b></div><div><small>Default risk</small><b>${risk}</b></div><div><small>Credit score</small><b>${a.bureau_score ?? 'N/A'}</b></div>
      </div></div>
      <div class="card"><h3>Checks</h3><ul class="checks">${d.checks.map(c => `<li class="${c.status}"><span class="ic">${c.status === 'PASS' ? '✓' : c.status === 'NOT_REACHED' ? '○' : '✕'}</span>
        <span>${esc(c.label)}${c.status !== 'PASS' && c.status !== 'NOT_REACHED' ? `<small>${esc(c.message)}</small>` : ''}</span></li>`).join('')}</ul></div>
      <div class="card"><h3>Timeline</h3><ul class="tl">${d.timeline.map(t => `<li>${esc(t.label)}<small>${time(t.at)}</small></li>`).join('')}</ul></div>
      <div class="card"><h3>Applicant</h3><dl class="kv">
        <dt>Age</dt><dd>${a.age_years ?? 'N/A'}</dd><dt>Gender</dt><dd>${esc(a.gender ?? 'N/A')}</dd>
        <dt>Occupation</dt><dd>${esc(OCC[a.employment_type] || a.employment_type || 'N/A')}</dd><dt>ID</dt><dd>${esc(a.id ?? 'N/A')}</dd>
        <dt>PIN code</dt><dd>${esc(a.pin_code ?? 'N/A')}</dd><dt>Politically exposed</dt><dd>${a.pep == null ? 'N/A' : a.pep ? 'Yes' : 'No'}</dd></dl></div>
    </div>`);
}

function guide(g) {
  if (!g) return '';
  const needed = g.needed.length ? `<div class="need"><small>What's needed</small><ul>${g.needed.map(n => `<li>${esc(n)}</li>`).join('')}</ul></div>` : '';
  return `${needed}<p class="hint">${esc(g.action)}${g.ask ? '' : ' <span class="muted">(Nothing to ask the borrower.)</span>'}</p>`;
}

function panel(d) {
  const p = st.panel; if (!p) return '';
  const spin = st.busy ? '<span class="spin"></span>' : '';
  if (p === 'approve' || p === 'reject') {
    const decision = p === 'approve' ? 'APPROVED' : 'REJECTED';
    return `<form class="panel stack" id="pform" onsubmit="return false">
      <label class="field"><span>Reason</span><select name="reason">${st.dash.reasons[decision].map(r => `<option value="${r.code}">${esc(r.label)}</option>`).join('')}</select></label>
      <label class="field"><span>Note (optional)</span><textarea name="note" maxlength="1000"></textarea></label>
      <div class="row"><button class="btn ${p === 'reject' ? 'red' : ''}" data-act="decide" data-decision="${decision}" ${st.busy ? 'disabled' : ''}>${spin || (p === 'approve' ? 'Confirm approval' : 'Confirm rejection')}</button>
      <button class="btn ghost" data-act="cancel">Cancel</button></div></form>`;
  }
  if (p === 'ask') return `<form class="panel stack" id="pform" onsubmit="return false">
      <label class="field"><span>Message to borrower</span><textarea name="message" maxlength="1000" placeholder="What should they update?">${esc(d.guidance?.ask || '')}</textarea></label>
      <div class="row"><button class="btn" data-act="ask" ${st.busy ? 'disabled' : ''}>${spin || 'Send'}</button><button class="btn ghost" data-act="cancel">Cancel</button></div></form>`;
  if (p === 'offer') {
    if (!st.options) return `<div class="panel muted">${spin} Finding terms that pass all checks…</div>`;
    if (!st.options.options.length) return `<div class="panel"><p class="muted" style="margin:0 0 10px">${esc(st.options.note)}</p><button class="btn ghost" data-act="cancel">Close</button></div>`;
    return `<div class="panel">${st.options.options.map(o => `<label class="opt ${st.pick === o.option ? 'on' : ''}"><input type="radio" name="opt" value="${o.option}" ${st.pick === o.option ? 'checked' : ''}>
      <span style="flex:1"><b>${inr(o.amount_inr)}</b> · ${o.tenure_months} months
      ${o.cost ? `<small class="offer-cost">Fees ${inr(o.cost.assumed_fees_inr)} · Interest ${inr(o.cost.estimated_interest_inr)} · Total ${inr(o.cost.estimated_total_instalments_inr + o.cost.assumed_fees_inr)}</small>` : ''}</span><span class="muted">EMI ${inr(o.monthly_emi_inr)}</span></label>`).join('')}
      <p class="muted offer-cost">Conditional estimate. The borrower must review the changed costs; acceptance re-runs the checks and returns the case to the manager.</p>
      <div class="row" style="margin-top:12px"><button class="btn" data-act="send-offer" ${st.busy ? 'disabled' : ''}>${spin || 'Send offer'}</button><button class="btn ghost" data-act="cancel">Cancel</button></div></div>`;
  }
  return '';
}

async function act(fn, done) {
  const id = st.open;
  st.busy = true; renderDetail();
  try { const detail = await fn(); if (done) toast(done); if (st.open === id) { st.detail = detail; st.panel = null; st.options = null; } await loadDash(true); }
  catch (e) { toast(e.message, true); }
  st.busy = false; renderDetail();
}

/* ── Events ─────────────────────────────────────────────────────────── */
document.addEventListener('click', async e => {
  const f = e.target.closest('[data-filter]');
  if (f) { st.filter = st.filter === f.dataset.filter && f.classList.contains('tile') ? 'all' : f.dataset.filter; return renderDash(); }
  const o = e.target.closest('[data-open]'); if (o) return openDrawer(o.dataset.open);
  if (e.target.id === 'shade') return closeDrawer();
  const p = e.target.closest('[data-panel]');
  if (p) {
    st.panel = st.panel === p.dataset.panel ? null : p.dataset.panel; st.options = null; st.pick = 0; renderDetail();
    if (st.panel === 'offer') {
      const id = st.open;
      try { const options = await api(`/api/v1/manager/applications/${encodeURIComponent(id)}/offer-options`, { method: 'POST' }); if (st.open === id && st.panel === 'offer') st.options = options; }
      catch (err) { toast(err.message, true); if (st.open === id) st.panel = null; }
      renderDetail();
    }
    return;
  }
  const opt = e.target.closest('.opt input'); if (opt) { st.pick = +opt.value; return renderDetail(); }
  const a = e.target.closest('[data-act]')?.dataset.act; if (!a) return;
  const base = () => `/api/v1/manager/applications/${encodeURIComponent(st.open)}`;
  if (a === 'close') return closeDrawer();
  if (a === 'cancel') { st.panel = null; return renderDetail(); }
  if (a === 'decide') {
    const form = $('#pform'), decision = e.target.closest('[data-act]').dataset.decision;
    const body = { decision, reason: form.reason.value, note: form.note.value.trim() };
    return act(() => api(base() + '/decision', { method: 'POST', body }), decision === 'APPROVED' ? 'Approved' : 'Rejected');
  }
  if (a === 'ask') {
    const message = $('#pform').message.value.trim();
    if (message.length < 10) return toast('Write a short message (10+ characters)', true);
    return act(() => api(base() + '/ask', { method: 'POST', body: { message } }), 'Sent to borrower');
  }
  if (a === 'send-offer') return act(() => api(base() + '/offer', { method: 'POST', body: { run_id: st.options.run_id, option: st.pick } }), 'Offer sent');
  if (a === 'resolve') {
    const r = st.resume, form = $('#resolve');
    r.note = form.note.value.trim(); r.reference = form.reference.value.trim();
    r.err = r.note.length < 10 ? 'Describe what was checked (at least 10 characters).'
      : r.reference.length < 2 ? 'Add a ticket or report ID as the reference.' : '';
    if (!r.err) {
      r.busy = true; renderDash(true);
      try {
        const out = await api('/api/v1/manager/model-health/resolve', { method: 'POST', body: { note: r.note, reference: r.reference } });
        st.resume = { note: '', reference: '', err: '', busy: false };
        toast('Automation resumed' + (out.rechecked ? ` · ${out.rechecked} re-checked` : ''));
      } catch (err) {
        r.err = err.message + (st.demo && /still present/.test(err.message) ? ' Click Simulate recovery first.' : '');
      }
      r.busy = false;
    }
    renderDash(true); return loadDash(true);
  }
  if (a === 'recheck') {
    e.target.disabled = true;
    try { const r = await api('/api/v1/manager/model-health/recheck', { method: 'POST' }); toast(`${r.rechecked} re-checked`); }
    catch (err) { toast(err.message, true); }
    return loadDash(true);
  }
  if (a === 'shift' || a === 'recover') {
    try { await api('/demo/cohort/' + (a === 'shift' ? 'shift' : 'recovery'), { method: 'POST' }); toast(a === 'shift' ? 'Drift simulated' : 'Recovery simulated'); }
    catch (err) { toast(err.message, true); }
    return loadDash(true);
  }
  if (a === 'reconnect') return boot();
  if (a === 'signin') {
    st.token = $('#signin-form').key.value.trim(); if (!st.token) return;
    try { await api('/api/v1/manager/dashboard'); $('#signin-err').textContent = ''; start(); }
    catch (err) { $('#signin-err').textContent = 'Access key not accepted'; }
  }
});
document.addEventListener('input', e => {
  if (e.target.id === 'application-search') { query = e.target.value.trim().toLowerCase(); if (st.dash) renderDash(); return; }
  const form = e.target.closest('#resolve'); if (!form) return;
  st.resume[e.target.name] = e.target.value;
});
document.addEventListener('keydown', e => { if (e.key === 'Escape' && st.open) closeDrawer(); });

/* The API can sleep between visits (free hosting). Wait for it with a time limit and retries.
   Resolves with the API's Response; 404 means "no demo here" and is returned, not retried. */
async function wake(url, onWait, limitMs = 150000) {
  const started = Date.now();
  for (let attempt = 1; ; attempt++) {
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = setTimeout(() => ctrl && ctrl.abort(), 15000);
    try {
      const res = await fetch(url, ctrl ? { cache: 'no-store', signal: ctrl.signal } : { cache: 'no-store' });
      clearTimeout(timer);
      // Any JSON reply comes from the API itself; proxy and sleep errors are HTML or timeouts.
      const type = res.headers && res.headers.get ? res.headers.get('content-type') || '' : '';
      if (res.ok || res.status === 404 || type.includes('json')) return res;
    } catch (e) { clearTimeout(timer); }
    const waited = Date.now() - started;
    if (waited > limitMs) throw new Error('The server did not respond');
    onWait(Math.round(waited / 1000), attempt);
    await new Promise(r => setTimeout(r, Math.min(2000 * attempt, 6000)));
  }
}

async function boot() {
  const waking = $('#waking');
  waking.innerHTML = '<div class="card wake"><span class="spin dark"></span><h2>Connecting…</h2></div>';
  waking.classList.remove('hidden'); $('#signin').classList.add('hidden');
  try {
    const res = await wake('/demo/session', seconds => {
      waking.innerHTML = `<div class="card wake"><span class="spin dark"></span><h2>Waking up the server…</h2>
        <p class="muted">It sleeps when nobody uses it. This takes up to a minute. ${seconds}s</p></div>`;
    });
    waking.classList.add('hidden');
    if (res.ok) { const s = await res.json(); st.token = s.token; st.demo = true; $('#demo').classList.remove('hidden'); return start(); }
    $('#signin').classList.remove('hidden');
  } catch (e) {
    waking.innerHTML = `<div class="card wake"><h2>Server is not responding</h2>
      <p class="muted">Try again in a moment.</p><button class="btn" data-act="reconnect">Try again</button></div>`;
  }
}
boot();
