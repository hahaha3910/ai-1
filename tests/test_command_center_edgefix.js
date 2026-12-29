/* EDGEFIX probes for app.js using the same DOM double style as
 * test_command_center_activity.js. Offline, synthetic data only.
 * Run: node --test tests/test_command_center_edgefix.js
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const app = fs.readFileSync(path.join(__dirname, '../command-center-mobile/app.js'), 'utf8');

function load(snapshot) {
  class Element {
    constructor() { this.children = []; this.value = ''; this._text = ''; this.attrs = {}; }
    appendChild(n) { this.children.push(n); return n; }
    removeChild(n) { this.children.splice(this.children.indexOf(n), 1); }
    setAttribute(k, v) { this.attrs[k] = v; }
    addEventListener() {}
    get firstChild() { return this.children[0]; }
    get options() { return this.children; }
    set textContent(v) { this.children = []; this._text = String(v); }
    get textContent() { return [this._text, ...this.children.map(c => c.textContent)].join(' '); }
  }
  const nodes = new Map();
  const document = {
    createElement: () => new Element(),
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); },
    addEventListener() {}
  };
  const context = { document, window: {}, setInterval: () => 1, clearInterval() {} };
  vm.runInNewContext(app, context);
  const body = { schema: 'command-center-mobile.snapshot.v1', generated_at: '2026-12-22T01:00:00+09:00', ...snapshot };
  const result = context.window.CommandCenterMobile.loadSnapshotText(JSON.stringify(body), 'fixture');
  assert.equal(result.ok, true, result.error);
  const get = id => document.getElementById(id);
  get.api = context.window.CommandCenterMobile;
  return get;
}
const ago = s => new Date(Date.parse('2026-12-22T01:00:00+09:00') - s * 1000).toISOString();
const H = 3600;

test('app and exporter share the >= rule and the configured threshold', () => {
  for (const [hours, label] of [[72, '3일'], [24, '1일'], [30, '30시간']]) {
    for (const [delta, stale] of [[-1, 0], [0, 1], [1, 1]]) {
      const when = ago(hours * H + delta);
      const $ = load({ staleThresholdHours: hours, tasks: [{ id: 'T', status: 'OPEN', updated_at: when }],
        agents: [{ id: 'a', last_sent_at: when }] });
      assert.match($('staleSummary').textContent, new RegExp(`${label} 이상 오래된 업무 ${stale}건 / 전체 1건`));
      assert.equal(/이상 경과/.test($('agentList').textContent), stale === 1);
    }
  }
});
test('invalid thresholds fall back to 72 hours', () => {
  for (const bad of [0, -5, '24', null, 1e9]) {
    const $ = load({ staleThresholdHours: bad, tasks: [{ id: 'T', status: 'OPEN', updated_at: ago(25 * H) }] });
    assert.match($('staleSummary').textContent, /3일 이상 오래된 업무 0건/);
  }
});
test('future records sort last and are labelled', () => {
  const $ = load({
    tasks: [{ id: 'T-F', updated_at: ago(-H) }, { id: 'T-OK', updated_at: ago(H) }],
    messages: [...Array.from({ length: 210 }, (_, i) => ({ id: 'F' + i, sender: 'a', time: ago(-H), text: 'future' })),
      { id: 'REAL', sender: 'a', time: ago(H), text: 'real-message' }]
  });
  assert.match($('taskList').children[0].textContent, /T-OK/);
  assert.match($('taskList').children[1].textContent, /미래 시각 기록/);
  assert.match($('messageList').children[0].textContent, /real-message/);
});
test('duplicate ids are kept and labelled, also for older snapshots', () => {
  const $ = load({ tasks: [{ id: 'D', status: 'OPEN', updated_at: ago(H) }, { id: 'D', status: 'DONE', updated_at: ago(2 * H) },
    { id: '__proto__', status: 'OPEN', updated_at: ago(H) }] });
  assert.equal($('taskList').children.length, 3);
  assert.equal($('taskList').textContent.match(/업무 ID 중복 2행 · 서로 다름: 상태/g).length, 2);
});
test('names are not repeated and unresolved aliases say so', () => {
  const $ = load({ agents: [{ id: 'chatgpt', name: 'chatgpt' }, { id: 'pickle-1', name: 'Pickle-1 (피클 1)' },
    { id: 'Pickle', name: 'Pickle', identity_status: 'ambiguous', identity_candidates: ['pickle-1', 'pickle-2'] }] });
  const cards = $('agentList').children.map(c => c.children[0].children[0].textContent.trim());
  assert.deepEqual(cards, ['chatgpt', 'Pickle-1 (피클 1)', 'Pickle']);
  assert.match($('agentList').children[2].textContent, /별칭 미해결 · 후보: pickle-1, pickle-2/);
});
test('missing totals read as unknown, never as zero', () => {
  const $ = load({ gates: { cost_krw: 0 } });
  const cards = $('overviewGrid').children.map(c => c.textContent.trim());
  assert.equal(cards.length, 6);
  cards.forEach(c => assert.match(c, /미확인/));
  assert.match($('approvalList').textContent, /미확인/);
});
test('overview shows cost and approvals from the snapshot', () => {
  const $ = load({ approvals: [{ id: 'REQ-1', text: '푸시 승인', requester: 'x', time: ago(H) }],
    aggregates: { approvals: { total: 1 }, costs: { reportRows: 2, recordedTotalKrw: 1200, unknownRows: 1 } } });
  assert.match($('overviewGrid').textContent, /1200원/);
  assert.match($('overviewAlerts').textContent, /비용 칸을 읽을 수 없는 보고 1건/);
  assert.match($('approvalList').textContent, /푸시 승인/);
});
test('an in-progress row without a recent send is not shown as running', () => {
  const $ = load({ agents: [{ id: 'a', state: 'working', last_sent_at: ago(100 * H) }, { id: 'b', state: 'working' },
    { id: 'c', state: 'working', last_sent_at: ago(H) }] });
  const badges = $('agentList').children.map(c => c.children[0].children[1]);
  assert.deepEqual(badges.map(b => /최근 발신 없음/.test(b.textContent)), [true, true, false]);
  assert.deepEqual(badges.map(b => b.className), ['badge tone-neutral', 'badge tone-neutral', 'badge tone-ok']);
});
test('impossible dates are unknown and times without an offset are KST', () => {
  const $ = load({ generated_at: '2026-03-03T00:00:00+09:00', agents: [
    { id: 'bad', last_sent_at: '2026-02-30' }, { id: 'day', last_sent_at: '2026-03-02' }, { id: 'local', last_sent_at: '2026-03-02 23:00' }] });
  const text = $('agentList').children.map(c => c.textContent);
  assert.match(text[0], /마지막 발신 기록: 미확인/);
  assert.match(text[1], /1일 전 \(03-02 00:00 KST/);
  assert.match(text[2], /1시간 전/);
});
test('last send is found before the message cap in old snapshots', () => {
  const messages = [{ id: 'old', sender: 'a', time: ago(50 * H) }];
  for (let i = 0; i < 250; i++) messages.push({ id: 'n' + i, sender: 'b', time: ago(H) });
  const $ = load({ agents: [{ id: 'a' }], messages });
  assert.match($('agentList').textContent, /마지막 발신 기록: 2일 전/);
});
test('future messages are listed apart from recent ones', () => {
  const $ = load({ messages: [{ id: 'f', sender: 'a', time: ago(-H), text: 'FUTURE' }, { id: 'n', sender: 'a', time: ago(H), text: 'NOW' }] });
  const rows = $('messageList').children.map(c => c.textContent);
  assert.match(rows[0], /NOW/);
  assert.match(rows[1], /최근 메시지로 치지 않음/);
  assert.match(rows[2], /FUTURE/);
});
test('unknown cost, hidden approvals, capped duplicates and unresolved names are visible', () => {
  const $ = load({ gates: { stop: false, main_unchanged: false, cost_krw: null },
    approvals: [{ id: 'R1', text: 'x', withdrawn_by_requester: true }],
    duplicate_tasks: [{ id: 'DUP', rows: 2, statuses: ['DONE', 'OPEN'], conflict_fields: ['status'] }],
    aggregates: { approvals: { total: 3 }, costs: { reportRows: 2, recordedTotalKrw: null, unknownRows: 2 },
      identity: { unresolvedCount: 1, unresolved: [{ name: 'Alex', candidates: ['a1'] }] } } });
  assert.match($('approvalList').textContent, /사용자 확인 전까지 표시[\s\S]*외 2건 더 있음/);
  assert.match($('duplicateList').textContent, /DUP[\s\S]*상태: DONE \/ OPEN/);
  assert.match($('unresolvedList').textContent, /Alex[\s\S]*후보: a1/);
  assert.doesNotMatch($('overviewGrid').textContent, /0원/);
  assert.doesNotMatch($('gatePills').textContent + $('gateNote').textContent, /STOP=TRUE|무변경|0원/);
});
test('an unproven agent is not counted as in progress and a known name is not repeated', () => {
  const $ = load({ agents: [{ id: 'bot1', name: '봇', state: 'working' }], messages: [{ id: 'm', sender: 'bot1', sender_raw: '봇', time: ago(100 * H) }] });
  assert.match($('agentSummary').textContent, /0\s+진행\s+1\s+진행 기록 · 최근 발신 없음/);
  assert.doesNotMatch($('messageList').textContent, /시트 표기/);
});
test('escaped secrets, bad offsets and over-long targets are refused', () => {
  const $ = load({ agents: [{ id: 'z', last_sent_at: '2026-12-21T10:00:00+99:99' }] });
  assert.match($('agentList').textContent, /마지막 발신 기록: 미확인/);
  const text = '{"schema":"command-center-mobile.snapshot.v1","tasks":[{"id":"T","title":"-----BEG\\u0049N PRIVATE ' + 'KEY-----"}]}';
  assert.equal($.api.loadSnapshotText(text, 'x').blocked, true);
  assert.equal($.api.buildCommand({ type: 'STATUS_CHECK', target: 'A'.repeat(41) }).ok, false);
  assert.equal($.api.buildCommand({ type: 'STATUS_CHECK', target: 'A'.repeat(40) }).ok, true);
});
test('a key body never reaches the command text and a vanished target is reset', () => {
  const $ = load({ agents: [{ id: 'A' }] });
  const head = '-----BEGIN PRIVATE ' + 'KEY-----', tail = '-----END PRIVATE ' + 'KEY-----';
  const made = $.api.buildCommand({ type: 'CUSTOM', target: 'ALL', detail: head + '\nQUJDREVGRw==\n' + tail + ' 끝' });
  assert.equal(made.ok, true);
  assert.doesNotMatch(made.jsonLine + made.tsvLine, /QUJDREVGRw/);
  assert.match(made.row.content, /끝/);
  $('commandTarget').value = 'A';
  $.api.loadSnapshotText(JSON.stringify({ schema: 'command-center-mobile.snapshot.v1', agents: [] }), 'x');
  assert.equal($('commandTarget').value, 'ALL');
});
test('a very deeply nested snapshot never throws', () => {
  const $ = load({});
  const text = '{"schema":"command-center-mobile.snapshot.v1","x":' + '['.repeat(200000) + ']'.repeat(200000) + '}';
  assert.doesNotThrow(() => $.api.loadSnapshotText(text, 'x')); // newer engines accept it, older ones refuse
});
