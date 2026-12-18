// Exercise the real browser scripts against deliberately delayed network replies.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

function page(kind) {
  const nodes = new Map(), requests = [];
  function node(id) {
    if (!nodes.has(id)) nodes.set(id, {
      innerHTML: '', _html: '', textContent: '', className: '',
      classList: { add() {}, remove() {}, contains() { return false; } },
      addEventListener() {}, querySelector() { return null; }, contains() { return false; },
      insertAdjacentHTML(_position, html) { this.innerHTML += html; },
    });
    return nodes.get(id);
  }
  node('#t-home').innerHTML = '<h1>Borrower home</h1>';
  const context = vm.createContext({
    console, crypto: { randomUUID: () => 'fixture-id' },
    document: { querySelector: node, addEventListener() {}, activeElement: null },
    window: { scrollTo() {} }, setTimeout: () => 1, clearTimeout() {},
    setInterval: () => 1, clearInterval() {},
    fetch: (url, options) => new Promise(resolve => requests.push({url, options, resolve})),
  });
  const source = readFileSync(new URL(`../frontend/${kind}/${kind}.js`, import.meta.url), 'utf8');
  vm.runInContext(source + '\n globalThis.controls = { st, ' +
    (kind === 'apply' ? 'go, loadStatus, submit, renderStatus' : 'loadDetail, openDrawer, closeDrawer') + ' };', context);
  return { controls: context.controls, nodes, requests, node };
}

const response = data => ({ ok: true, status: 200, json: async () => data });

test('a delayed status reply cannot reopen a page after Done', async () => {
  const p = page('apply'), c = p.controls;
  c.st.view = 'status'; c.st.access = {application_id: 'A', pin: '123456'};
  const pending = c.loadStatus(true);
  c.go('home');
  p.requests.find(r => r.url.endsWith('/status')).resolve(response({status:'IN_REVIEW'}));
  await pending;
  assert.equal(c.st.view, 'home');
  assert.equal(c.st.status, null);
  assert.match(p.node('#app').innerHTML, /Borrower home/);
});

test('submission clears the consumed bank link before later evidence updates', async () => {
  const p = page('apply'), c = p.controls;
  c.st.link = 'consumed-on-submit'; c.st.consent = true;
  const pending = c.submit();
  p.requests.find(r => r.url.endsWith('/applications')).resolve(response({application_id:'A',pin:'123456',status:{status:'IN_REVIEW'}}));
  await pending;
  assert.equal(c.st.link, null);
  assert.equal(c.st.consent, false);
  assert.equal(c.st.view, 'done');
});

function detail(id) {
  return { application_id:id, stage:'auto_approved', applicant:{name:id}, numbers:{},
    can_decide:false, checks:[], timeline:[] };
}

test('a late case response cannot replace the manager\'s newly opened case', async () => {
  const p = page('manager'), c = p.controls;
  c.openDrawer('A'); c.openDrawer('B');
  p.requests.find(r => r.url.endsWith('/B')).resolve(response(detail('B')));
  await new Promise(resolve => setImmediate(resolve));
  p.requests.find(r => r.url.endsWith('/A')).resolve(response(detail('A')));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(c.st.open, 'B');
  assert.equal(c.st.detail.application_id, 'B');
});

test('closing the drawer discards its outstanding network reply', async () => {
  const p = page('manager'), c = p.controls;
  c.openDrawer('A'); c.closeDrawer();
  p.requests.find(r => r.url.endsWith('/A')).resolve(response(detail('A')));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(c.st.open, null);
  assert.equal(c.st.detail, null);
});
