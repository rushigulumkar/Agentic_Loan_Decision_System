'use strict';
const $ = s => document.querySelector(s);
const app = $('#app');
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2)).replace(/-/g, '');
const inr = n => n == null ? 'N/A' : '₹' + Math.round(n).toLocaleString('en-IN');
const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const OCCUPATIONS = [['salaried','Salaried'],['self_employed','Self-employed'],['business','Business owner'],['other','Other']];

const st = {
  view: 'home', step: 1, product: null, quote: null, busy: false, err: '',
  f: { full_name:'', age_years:'', gender:'Male', pin_code:'', employment_type:'salaried', id_type:'PAN', id_number:'', pep:false,
       monthly_income_inr:'', existing_monthly_obligations_inr:'', essential_monthly_expenses_inr:'',
       requested_amount_inr:300000, tenure_months:36 },
  kfs:false, consent:false, link:null, key:uid(),
  access:null, status:null, upd:null, poll:null, navigation:0, statusRequest:0, demos:[],
};

async function api(path, opt = {}) {
  const res = await fetch('/api/v1/applicant' + path, {
    method: opt.method || 'GET', headers: opt.body ? {'Content-Type':'application/json'} : {},
    body: opt.body ? JSON.stringify(opt.body) : undefined, cache: 'no-store' });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let d = data.detail;
    if (Array.isArray(d)) d = (d[0]?.msg || 'Check your details').replace(/^Value error, /, '');
    throw new Error(d || 'Something went wrong. Try again.');
  }
  return data;
}

function toast(text, bad) {
  const t = document.createElement('div'); t.className = 'toast' + (bad ? ' bad' : ''); t.textContent = text;
  document.body.appendChild(t); setTimeout(() => t.remove(), 3200);
}

function go(view) {
  st.navigation++; st.statusRequest++; st.view = view; st.err = '';
  clearInterval(st.poll); st.poll = null;
  if (view === 'home') { st.access = null; st.status = null; st.upd = null; st.link = null; st.consent = false; }
  render(); window.scrollTo(0, 0);
}

/* ── Render ─────────────────────────────────────────────────────────── */
function render() {
  if (st.view === 'home') {
    app.innerHTML = $('#t-home').innerHTML;
    if (st.demos.length) app.insertAdjacentHTML('beforeend', `
      <section class="card demo-cases"><h2>Explore the demo</h2>
      <p class="muted">${st.demos.length} fictional applications with different income, loan and evidence scenarios. No real bank connection.</p>
      <label class="field"><span>Sample application</span><select id="demo-case">${st.demos.map((d,i) => `<option value="${i}">${esc(d.name)} · ${esc(d.scenario || '')}</option>`).join('')}</select></label>
      <button class="btn" data-act="demo-open">Open sample status</button></section>`);
    return;
  }
  if (st.view === 'apply') return renderApply();
  if (st.view === 'done') return renderDone();
  if (st.view === 'track') return renderTrack();
  if (st.view === 'status') return renderStatus();
}

const field = (name, label, attrs = '') =>
  `<label class="field"><span>${label}</span><input type="text" name="${name}" value="${esc(st.f[name])}" ${attrs}></label>`;
const moneyField = (obj, name, label) =>
  `<label class="field"><span>${label}</span><div class="money"><input type="number" min="0" step="500" inputmode="numeric" name="${name}" value="${esc(obj[name])}"></div></label>`;
const seg = (name, opts, value) =>
  `<div class="seg" data-seg="${name}">${opts.map(([v, l]) => `<button type="button" data-v="${v}" class="${String(value) === String(v) ? 'on' : ''}">${l}</button>`).join('')}</div>`;

function renderApply() {
  const s = st.step, titles = ['About you', 'Money', 'Loan', 'Bank'];
  let body = '';
  if (s === 1) body = `
    <div class="stack">
      ${field('full_name', 'Full name', 'autocomplete="name"')}
      <div class="grid2">${field('age_years', 'Age', 'inputmode="numeric"')}${field('pin_code', 'PIN code', 'inputmode="numeric" maxlength="6"')}</div>
      <label class="field"><span>Gender</span>${seg('gender', [['Male','Male'],['Female','Female'],['Other','Other']], st.f.gender)}</label>
      <label class="field"><span>Occupation</span><select name="employment_type">${OCCUPATIONS.map(([v, l]) => `<option value="${v}" ${st.f.employment_type === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
      <div class="grid2">
        <label class="field"><span>ID type</span>${seg('id_type', [['PAN','PAN'],['AADHAAR','Aadhaar']], st.f.id_type)}</label>
        ${field('id_number', st.f.id_type === 'PAN' ? 'PAN' : 'Aadhaar number', 'autocomplete="off" style="text-transform:uppercase"')}
      </div>
      <label class="field"><span>Politically exposed person?</span>${seg('pep', [[false,'No'],[true,'Yes']], st.f.pep)}</label>
    </div>`;
  if (s === 2) body = `
    <div class="stack">
      ${moneyField(st.f, 'monthly_income_inr', 'Monthly income (take-home)')}
      ${moneyField(st.f, 'existing_monthly_obligations_inr', 'Existing EMIs per month')}
      ${moneyField(st.f, 'essential_monthly_expenses_inr', 'Monthly living expenses')}
    </div>`;
  if (s === 3) body = loanBlock(st.f) + `
    <label class="check" style="margin-top:16px"><input type="checkbox" id="kfs" ${st.kfs ? 'checked' : ''}><span>I have read the Key Fact Statement</span></label>`;
  if (s === 4) body = bankBlock(st.link, st.consent);
  app.innerHTML = `
    <div class="steps">${titles.map((_, i) => `<div class="${i < s ? 'on' : ''}"></div>`).join('')}</div>
    <div class="card">
      <div class="stephead"><h2>${titles[s - 1]}</h2><small>Step ${s} of 4</small></div>
      <form id="form" autocomplete="on" onsubmit="return false">${body}</form>
      <div class="err" id="err">${esc(st.err)}</div>
      <div class="nav">
        <button class="btn ghost" data-act="back">${s === 1 ? 'Cancel' : 'Back'}</button>
        <button class="btn" data-act="next" ${st.busy ? 'disabled' : ''}>${s === 4 ? (st.busy ? '<span class="spin"></span>' : 'Submit application') : 'Continue'}</button>
      </div>
    </div>`;
  if (s === 3) refreshQuote(st.f);
}

function loanBlock(obj) {
  const p = st.product;
  if (!p) return '<p class="muted">Loading…</p>';
  return `
    <label class="field"><span>Amount</span><div class="amount" id="amt">${inr(obj.requested_amount_inr)}</div>
      <input type="range" name="requested_amount_inr" min="${p.minimum_amount_inr}" max="${p.maximum_amount_inr}" step="${p.amount_step_inr}" value="${obj.requested_amount_inr}"></label>
    <label class="field" style="margin-top:14px"><span>Tenure</span>
      <div class="chips" data-chips>${p.tenure_options_months.map(m => `<button type="button" data-m="${m}" class="${+obj.tenure_months === m ? 'on' : ''}">${m} months</button>`).join('')}</div></label>
    <div class="emi"><span class="muted">Monthly EMI</span><span class="big" id="emi"></span></div>
    <div class="kfs"><h3>Key Fact Statement</h3><dl class="kv" id="kfsbox"></dl></div>`;
}

function bankBlock(link, consent) {
  if (st.product && !st.product.bank_available)
    return `<div class="bank"><div class="icon">🏦</div><div><b>Bank connection isn't set up yet</b><div class="muted">A loan manager will review your application.</div></div></div>`;
  if (link)
    return `<div class="bank ok"><div class="icon">✓</div><div><b>Bank connected</b><div class="muted">3 months of statements shared</div></div></div>`;
  return `
    <label class="check"><input type="checkbox" id="consent" ${consent ? 'checked' : ''}><span>I allow my last 3 months of bank statements to be shared for this application</span></label>
    <div class="bank" style="margin-top:14px"><div class="icon">🏦</div><div style="flex:1"><b>Connect bank</b><div class="muted">Account Aggregator</div></div>
      <button type="button" class="btn lime" data-act="bank" ${st.busy ? 'disabled' : ''}>${st.busy ? '<span class="spin"></span>' : 'Connect'}</button></div>`;
}

let qTimer;
function refreshQuote(obj) {
  clearTimeout(qTimer);
  qTimer = setTimeout(async () => {
    try {
      const q = await api(`/quote?amount=${obj.requested_amount_inr}&tenure=${obj.tenure_months}`);
      st.quote = q;
      const e = $('#emi'); if (e) e.textContent = inr(q.monthly_emi_inr);
      const k = $('#kfsbox');
      if (k) k.innerHTML = [
        ['Interest rate', `${q.interest_rate_annual_pct}% ${q.interest_type.toLowerCase()}`], ['APR', q.apr_pct + '%'],
        ['Processing fee', inr(q.processing_fee_inr)], ['You receive', inr(q.net_disbursed_inr)],
        ['Total interest', inr(q.total_interest_inr)], ['Total payable', inr(q.total_payable_inr)],
      ].map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join('');
    } catch (e) { /* keep previous quote */ }
  }, 150);
}

function readForm(obj) {
  const form = $('#form'); if (!form) return;
  for (const el of form.querySelectorAll('input[name],select[name]')) obj[el.name] = el.type === 'range' ? +el.value : el.value.trim();
  const k = $('#kfs'); if (k) st.kfs = k.checked;
  const c = $('#consent'); if (c) st.consent = c.checked;
}

function validate(step) {
  const f = st.f, n = v => v !== '' && !isNaN(+v);
  if (step === 1) {
    if (f.full_name.length < 2) return 'Enter your full name';
    if (!n(f.age_years) || f.age_years < 18 || f.age_years > 100) return 'Enter your age (18 or above)';
    if (!/^[1-9][0-9]{5}$/.test(f.pin_code)) return 'Enter a 6-digit PIN code';
    const id = f.id_number.replace(/\s/g, '').toUpperCase();
    if (f.id_type === 'PAN' && !/^[A-Z]{5}[0-9]{4}[A-Z]$/.test(id)) return 'Enter a valid PAN, e.g. ABCDE1234F';
    if (f.id_type === 'AADHAAR' && !/^[2-9][0-9]{11}$/.test(id)) return 'Enter a valid 12-digit Aadhaar number';
  }
  if (step === 2) {
    if (!n(f.monthly_income_inr) || +f.monthly_income_inr <= 0) return 'Enter your monthly income';
    if (!n(f.existing_monthly_obligations_inr) || +f.existing_monthly_obligations_inr < 0) return 'Enter existing EMIs (0 if none)';
    if (!n(f.essential_monthly_expenses_inr) || +f.essential_monthly_expenses_inr < 0) return 'Enter monthly living expenses (0 or above)';
  }
  if (step === 3 && !st.kfs) return 'Please read and accept the Key Fact Statement';
  return '';
}

const figures = o => ({ monthly_income_inr: +o.monthly_income_inr, existing_monthly_obligations_inr: +o.existing_monthly_obligations_inr,
                        essential_monthly_expenses_inr: +o.essential_monthly_expenses_inr });

async function connectBank(obj, extra = {}) {
  if (!st.consent) { st.err = 'Tick the consent box first'; return render(); }
  const navigation = st.navigation; st.statusRequest++;
  st.busy = true; st.err = ''; render();
  try { const r = await api('/bank-link', { method: 'POST', body: { ...figures(obj), consent: true, ...extra } }); if (navigation === st.navigation) st.link = r.link_id; }
  catch (e) { st.err = e.message; }
  st.busy = false; if (navigation === st.navigation) render();
}

async function submit() {
  st.busy = true; st.err = ''; render();
  const f = st.f;
  try {
    const r = await api('/applications', { method: 'POST', body: {
      request_key: st.key, full_name: f.full_name, age_years: +f.age_years, gender: f.gender, pin_code: f.pin_code,
      employment_type: f.employment_type, id_type: f.id_type, id_number: f.id_number.replace(/\s/g, '').toUpperCase(),
      pep: f.pep === true || f.pep === 'true', ...figures(f), requested_amount_inr: +f.requested_amount_inr,
      tenure_months: +f.tenure_months, kfs_acknowledged: true, bank_link_id: st.link } });
    st.access = { application_id: r.application_id, pin: r.pin }; st.status = r.status; st.busy = false;
    st.link = null; st.consent = false; st.upd = null;
    go('done');
  } catch (e) { st.busy = false; st.err = e.message; render(); }
}

function renderDone() {
  const a = st.access;
  app.innerHTML = `
    <div class="card">
      <h2>Application submitted</h2>
      <div class="creds"><div><small>Application ID</small><b>${esc(a.application_id)}</b></div><div><small>PIN</small><b>${esc(a.pin)}</b></div></div>
      <p class="muted" style="margin:0 0 18px">Save these to check your status.</p>
      <button class="btn" data-act="see">See status</button>
    </div>`;
}

function renderTrack() {
  app.innerHTML = `
    <div class="card" style="max-width:440px;margin:20px auto">
      <h2 style="margin-bottom:18px">Check my application</h2>
      <form id="form" class="stack" onsubmit="return false">
        <label class="field"><span>Application ID</span><input type="text" name="application_id" placeholder="LOAN-…" style="text-transform:uppercase"></label>
        <label class="field"><span>PIN</span><input type="password" name="pin" inputmode="numeric" maxlength="6"></label>
      </form>
      <div class="err">${esc(st.err)}</div>
      <div class="nav"><button class="btn ghost" data-act="home">Back</button><button class="btn" data-act="lookup">Open</button></div>
    </div>`;
}

async function loadStatus(quiet) {
  if (st.view !== 'status' || !st.access || (quiet && st.busy)) return;
  const navigation = st.navigation, request = ++st.statusRequest, access = st.access;
  try {
    const status = await api('/status', { method: 'POST', body: access });
    if (st.navigation !== navigation || st.view !== 'status' || request !== st.statusRequest || st.access !== access) return;
    st.status = status; if (!quiet || !st.upd) renderStatus();
  } catch (e) { if (!quiet && st.navigation === navigation && request === st.statusRequest) { st.err = e.message; st.view = 'track'; renderTrack(); } }
}

function renderStatus() {
  const v = st.status; if (!v || st.view !== 'status') return;
  const final = v.status === 'APPROVED' || v.status === 'REJECTED';
  const icons = { APPROVED: '✓', REJECTED: '✕', IN_REVIEW: '⋯', INFO_NEEDED: '!', OFFER: '₹' };
  let extra = '';
  if (v.status === 'APPROVED') extra = `<dl class="kv"><dt>Amount</dt><dd>${inr(v.loan.amount_inr)}</dd><dt>Tenure</dt><dd>${v.loan.tenure_months} months</dd><dt>EMI</dt><dd>${inr(v.loan.monthly_emi_inr)}</dd></dl>`;
  if (v.status === 'REJECTED') extra = `<p class="muted" style="margin:0">Reason: ${esc(v.reason)}</p>`;
  if (v.status === 'OFFER') extra = `
    <div class="offer"><dl class="kv"><dt>Amount</dt><dd>${inr(v.offer.amount_inr)}</dd><dt>Tenure</dt><dd>${v.offer.tenure_months} months</dd>
      <dt>EMI</dt><dd>${inr(v.offer.monthly_emi_inr)}</dd><dt>Interest rate</dt><dd>${v.offer.interest_rate_annual_pct}%</dd>
      ${v.offer.cost ? `<dt>Fees</dt><dd>${inr(v.offer.cost.assumed_fees_inr)}</dd><dt>You receive</dt><dd>${inr(v.offer.cost.net_disbursement_inr)}</dd><dt>Estimated interest</dt><dd>${inr(v.offer.cost.estimated_interest_inr)}</dd><dt>Total payable</dt><dd>${inr(v.offer.cost.estimated_total_instalments_inr + v.offer.cost.assumed_fees_inr)}</dd>` : ''}</dl>
      <p>Conditional offer. Accepting re-runs the checks; a manager must still approve.</p>
      <ul>${(v.offer.conditions || []).map(c => `<li>${esc(c)}</li>`).join('')}</ul></div>
    <div class="row" style="margin-top:16px"><button class="btn" data-act="accept" ${st.busy ? 'disabled' : ''}>Accept offer</button><button class="btn ghost" data-act="decline" ${st.busy ? 'disabled' : ''}>Decline</button></div>`;
  if (v.status === 'INFO_NEEDED') {
    st.upd = st.upd || { ...v.form };
    extra = `<div class="note"><b>Loan manager:</b> ${esc(v.message || 'Please update your details.')}</div>
      <form id="form" class="stack" style="margin-top:18px" onsubmit="return false">
        <div class="grid2">${moneyField(st.upd, 'monthly_income_inr', 'Monthly income')}${moneyField(st.upd, 'existing_monthly_obligations_inr', 'Existing EMIs')}</div>
        ${moneyField(st.upd, 'essential_monthly_expenses_inr', 'Monthly living expenses')}
        <label class="field"><span>Occupation</span><select name="employment_type">${OCCUPATIONS.map(([o, l]) => `<option value="${o}" ${st.upd.employment_type === o ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
        ${loanBlock(st.upd)}
        ${bankBlock(st.link, st.consent)}
      </form>
      <div class="err">${esc(st.err)}</div>
      <button class="btn" data-act="update" ${st.busy ? 'disabled' : ''}>${st.busy ? '<span class="spin"></span>' : 'Send update'}</button>`;
  }
  const steps = [['Submitted', true], ['Checking', true], ['Decision', final]];
  app.innerHTML = `
    <div class="card status ${v.status}">
      <div class="progress">${steps.map(([l, d], i) => `${i ? `<span class="line ${d ? 'done' : ''}"></span>` : ''}<span class="p ${d ? 'done' : ''}"><i>${d ? '✓' : i + 1}</i>${l}</span>`).join('')}</div>
      <div class="ico">${icons[v.status]}</div>
      <h2>${esc(v.headline)}</h2>
      <p class="muted" style="margin:0 0 18px">${esc(v.application_id)} · ${inr(v.loan.amount_inr)} · ${v.loan.tenure_months} months</p>
      ${extra}
    </div>
    <p style="text-align:center;margin-top:18px"><button class="link" data-act="home">Done</button></p>`;
  if (v.status === 'INFO_NEEDED') refreshQuote(st.upd);
  clearInterval(st.poll);
  if (v.status === 'IN_REVIEW') st.poll = setInterval(() => loadStatus(true), 10000);
}

async function sendUpdate() {
  readForm(st.upd);
  const u = st.upd, n = x => x !== '' && x != null && !isNaN(+x);
  if (!n(u.monthly_income_inr) || +u.monthly_income_inr <= 0 || !n(u.existing_monthly_obligations_inr) || +u.existing_monthly_obligations_inr < 0 || !n(u.essential_monthly_expenses_inr) || +u.essential_monthly_expenses_inr < 0) {
    st.err = 'Fill in all amounts'; return renderStatus();
  }
  st.statusRequest++; st.busy = true; st.err = ''; renderStatus();
  try {
    st.status = await api(`/applications/${encodeURIComponent(st.access.application_id)}/update`, { method: 'POST', body: {
      pin: st.access.pin, request_id: uid(), ...figures(u), requested_amount_inr: +u.requested_amount_inr,
      tenure_months: +u.tenure_months, employment_type: u.employment_type, bank_link_id: st.link } });
    st.upd = null; st.link = null; st.consent = false; toast('Update sent');
  } catch (e) { st.err = e.message; }
  st.busy = false; renderStatus();
}

async function answerOffer(accept) {
  st.statusRequest++; st.busy = true; renderStatus();
  try {
    st.status = await api(`/applications/${encodeURIComponent(st.access.application_id)}/offer`, { method: 'POST',
      body: { pin: st.access.pin, request_id: uid(), accept } });
    toast(accept ? 'Offer accepted' : 'Offer declined');
  } catch (e) { toast(e.message, true); }
  st.busy = false; renderStatus();
}

/* ── Events ─────────────────────────────────────────────────────────── */
app.addEventListener('click', async e => {
  const go_ = e.target.closest('[data-go]');
  if (go_) { if (go_.dataset.go === 'apply') { if (!st.product) return toast('Loading the loan product. Please try again shortly.', true); st.step = 1; st.key = uid(); st.link = null; st.kfs = false; st.consent = false; } return go(go_.dataset.go); }
  const segBtn = e.target.closest('.seg button');
  if (segBtn) {
    const name = segBtn.parentElement.dataset.seg; readForm(st.f);
    st.f[name] = name === 'pep' ? segBtn.dataset.v === 'true' : segBtn.dataset.v; return render();
  }
  const chip = e.target.closest('[data-chips] button');
  if (chip) {
    const obj = st.view === 'status' ? st.upd : st.f; readForm(obj); obj.tenure_months = +chip.dataset.m;
    chip.parentElement.querySelectorAll('button').forEach(b => b.classList.toggle('on', b === chip));
    return refreshQuote(obj);
  }
  const act = e.target.closest('[data-act]')?.dataset.act; if (!act) return;
  if (st.busy) return;
  if (act === 'demo-open') {
    const demo = st.demos[+$('#demo-case').value]; if (!demo) return;
    st.access = { application_id: demo.application_id, pin: demo.pin };
    st.upd = null; st.link = null; st.consent = false; st.status = null;
    go('status'); return loadStatus(false);
  }
  if (act === 'back') { readForm(st.f); st.err = ''; if (st.step === 1) return go('home'); st.step--; return render(); }
  if (act === 'next') {
    readForm(st.f); st.err = validate(st.step); if (st.err) return render();
    if (st.step < 4) { st.step++; return render(); }
    return submit();
  }
  if (act === 'bank') {
    if (st.view === 'status') { readForm(st.upd); return connectBank(st.upd, { application_id: st.access.application_id, pin: st.access.pin }).then(renderStatus); }
    readForm(st.f); return connectBank(st.f);
  }
  if (act === 'see') return go('status');
  if (act === 'home') return go('home');
  if (act === 'lookup') {
    const form = $('#form'); const id = form.application_id.value.trim().toUpperCase(), pin = form.pin.value.trim();
    if (!id || !/^[0-9]{6}$/.test(pin)) { st.err = 'Enter your application ID and 6-digit PIN'; return renderTrack(); }
    st.access = { application_id: id, pin }; st.err = ''; st.upd = null; st.status = null; st.link = null; st.consent = false; go('status');
    return loadStatus(false);
  }
  if (act === 'update') return sendUpdate();
  if (act === 'accept') return answerOffer(true);
  if (act === 'decline') return answerOffer(false);
});

app.addEventListener('input', e => {
  if (e.target.type === 'range') {
    const obj = st.view === 'status' ? st.upd : st.f; obj.requested_amount_inr = +e.target.value;
    const a = $('#amt'); if (a) a.textContent = inr(obj.requested_amount_inr); refreshQuote(obj);
  }
  if (e.target.id === 'consent') st.consent = e.target.checked;
  if (e.target.id === 'kfs') st.kfs = e.target.checked;
});
app.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); app.querySelector('[data-act="next"],[data-act="lookup"]')?.click(); }
});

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

(async function boot() {
  render();
  try {
    const banner = $('#wake');
    const res = await wake('/api/v1/applicant/product', seconds => {
      banner.textContent = `Waking up the server… it sleeps when nobody uses it (${seconds}s)`; banner.classList.remove('hidden');
    });
    banner.classList.add('hidden');
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || 'Applications are not open');
    st.product = data;
    if (st.product.mode === 'SYNTHETIC_DEMO') $('#mode').classList.remove('hidden');
    if (st.product.mode === 'SYNTHETIC_DEMO') {
      try {
        const response = await fetch('/demo/session', { cache: 'no-store' });
        const session = await response.json();
        if (response.ok && session.mode === 'SYNTHETIC_DEMO') st.demos = session.seeded_applicants || [];
        if (st.view === 'home') render();
      } catch (e) { /* normal application flow still works without the sample picker */ }
    }
  } catch (e) {
    $('#wake').classList.add('hidden');
    app.innerHTML = /did not respond/.test(e.message)
      ? `<div class="card"><h2>Server is not responding</h2><p class="muted">Try again in a moment.</p><button class="btn" onclick="location.reload()">Try again</button></div>`
      : `<div class="card"><h2>Applications are closed</h2><p class="muted">${esc(e.message)}</p></div>`;
  }
})();
