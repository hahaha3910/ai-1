/* Offline Node DOM-double probes for sender-evidence rendering.
 * No browser, network, packages or real agent data. Real-browser coverage is
 * separate in test_command_center_mobile.py.
 * Run: node --test tests/test_command_center_activity.js
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const app = fs.readFileSync(path.join(__dirname, '../command-center-mobile/app.js'), 'utf8');

function loadApp() {
  class Element {
    constructor(tag) {
      this.tagName = tag;
      this.children = [];
      this.value = '';
      this._text = '';
    }
    appendChild(node) { this.children.push(node); return node; }
    removeChild(node) { this.children.splice(this.children.indexOf(node), 1); }
    setAttribute() {}
    addEventListener() {}
    get firstChild() { return this.children[0]; }
    get options() { return this.children; }
    set textContent(value) { this.children = []; this._text = String(value); }
    get textContent() { return [this._text, ...this.children.map(c => c.textContent)].join(' '); }
  }
  const nodes = new Map();
  const document = {
    createElement: tag => new Element(tag),
    getElementById(id) {
      if (!nodes.has(id)) nodes.set(id, new Element(id));
      return nodes.get(id);
    },
    addEventListener() {}
  };
  const context = {document, window: {}, setInterval: () => 1, clearInterval() {}};
  vm.runInNewContext(app, context);
  return {api: context.window.CommandCenterMobile, document};
}

const now = '2026-12-22T01:00:00+09:00';
function snapshot(agents, messages = [], generated_at = now) {
  return JSON.stringify({schema: 'command-center-mobile.snapshot.v1', synthetic: true,
    generated_at, agents, messages});
}
function cards(document) {
  return document.getElementById('agentList').children.map(x => x.textContent);
}

test('legacy assignment timestamp and registered connection do not imply a send', () => {
  const {api, document} = loadApp();
  const result = api.loadSnapshotText(snapshot([{
    id: 'agent-a', name: 'Agent A', state: 'working', last_active_at: now,
    last_verified_at: now, connection_registered: true
  }]), 'fixture');
  assert.equal(result.ok, true);
  assert.match(cards(document)[0], /업무 진행/);
  assert.match(cards(document)[0], /마지막 발신 기록: 미확인/);
  assert.match(cards(document)[0], /연결 등록 기록: 예/);
  assert.match(document.getElementById('snapshotMeta').textContent, /실시간 연결 미확인/);
});
test('older send remains stale even with a future message or recent registry date', () => {
  const {api, document} = loadApp();
  assert.equal(api.loadSnapshotText(snapshot([{
    id: 'agent-a', state: 'working', last_sent_at: '2026-12-18T00:00:00+09:00',
    last_verified_at: now, connection_registered: false
  }], [{id: 'm-future', sender: 'agent-a', time: '2026-12-23T00:00:00+09:00'}]), 'fixture').ok, true);
  let card = cards(document)[0];
  assert.match(card, /발신 기록 72시간 이상 경과/);
  assert.match(card, /연결 등록 기록: 아니오/);
  assert.equal(api.refreshNow('manual'), true);
  assert.match(cards(document)[0], /발신 기록 72시간 이상 경과/);
});
test('legacy fallback uses exact sender id not display name or unrelated sender', () => {
  const {api, document} = loadApp();
  const result = api.loadSnapshotText(snapshot([
    {id: 'agent-a', name: 'Agent A'}, {id: 'agent-b', name: 'Agent B'}
  ], [
    {id: 'm-1', sender: 'Agent A', time: now},
    {id: 'm-2', sender: 'agent-b', time: '2026-12-21T23:00:00+09:00'}
  ]), 'fixture');
  assert.equal(result.ok, true);
  assert.match(cards(document)[0], /마지막 발신 기록: 미확인/);
  assert.match(cards(document)[1], /마지막 발신 기록: 2시간 전/);
  assert.match(cards(document)[1], /연결 등록 기록: 미확인/);
});
test('missing snapshot time or future verification does not become present activity', () => {
  const {api, document} = loadApp();
  const agent = {id: 'agent-a', last_sent_at: now, last_verified_at: now,
    connection_registered: true};
  assert.equal(api.loadSnapshotText(snapshot([agent], [], ''), 'fixture').ok, true);
  assert.match(cards(document)[0], /마지막 발신 기록: 미확인/);
  assert.match(cards(document)[0], /확인 시각: 미확인/);
  assert.equal(api.loadSnapshotText(snapshot([agent], [], '2026-12-21T01:00:00+09:00'), 'fixture').ok, true);
  assert.match(cards(document)[0], /마지막 발신 기록: 미확인/);
  assert.match(cards(document)[0], /확인 시각: 미확인/);
});
