/*
 * AI-LAB Offline Studio — STUDIO-MVP-01 app UI (DOM 배선)
 * - 모든 사용자 입력은 textContent / DOM API로만 화면에 표시한다(innerHTML에 사용자 값 금지).
 * - 외부 통신 코드 없음(네트워크 요청 API·외부 URL·외부 스크립트 미사용).
 * - 저장·내보내기 전 민감값 스캔 → 감지 시 fail-closed(차단).
 */
(function () {
  'use strict';

  var C = window.StudioCore;
  var DATA = window.STUDIO_DATA || { problems: [] };
  var SCEN = (window.STUDIO_SCENARIOS && window.STUDIO_SCENARIOS.scenarios) || {};
  var SI = window.StudioIntegrations || null;
  var STORAGE_KEY = 'studio-mvp-01:v1';
  var STOP_LATCH_KEY = 'studio-mvp-01:stop-latch';
  // L-09 보강: JSON·스킬 카드 번들 불러오기 파일 크기 상한(1MB). 초과 시 읽지 않고 거부한다.
  var MAX_IMPORT_FILE_BYTES = 1024 * 1024;
  var slot = {
    bundle: null,
    bundleSource: '기본 내장 샘플',
    adapterStates: {},
    approved: false,
    lastGateToolId: ''
  };

  var project = null;
  var ui = {
    step: 1,
    showErrors: {},
    defects: [],
    customFields: [],
    lastHtml: '',
    toastTimer: null,
    saveTimer: null
  };
  var fieldBindings = [];

  // ------------------------------------------------------------------
  // DOM 도우미
  // ------------------------------------------------------------------
  function byId(id) { return document.getElementById(id); }
  function clear(node) { while (node && node.firstChild) { node.removeChild(node.firstChild); } }
  function mk(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) { el.className = cls; }
    if (text !== undefined && text !== null) { el.textContent = String(text); }
    return el;
  }
  function err(id, message) { var el = byId(id); if (el) { el.textContent = message || ''; } }
  function clampText(v, max) {
    var s = String(v === undefined || v === null ? '' : v);
    s = s.replace(/\r\n?/g, '\n').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '');
    if (typeof max === 'number' && max > 0 && s.length > max) { s = s.slice(0, max); }
    return s;
  }
  function toast(message) {
    var el = byId('toast');
    el.textContent = message;
    el.classList.add('show');
    if (ui.toastTimer) { clearTimeout(ui.toastTimer); }
    ui.toastTimer = setTimeout(function () { el.classList.remove('show'); }, 3600);
  }
  function setBanner(message, kind) {
    var el = byId('banner');
    if (!message) { el.hidden = true; el.textContent = ''; return; }
    el.hidden = false;
    el.className = 'banner ' + (kind || 'info');
    el.textContent = message;
  }
  function summarizeFindings(findings) {
    var counts = {};
    for (var i = 0; i < findings.length; i++) { counts[findings[i].type] = (counts[findings[i].type] || 0) + 1; }
    return Object.keys(counts).map(function (k) { return k + ' ' + counts[k] + '건'; }).join(', ');
  }
  function getProblem(id) {
    if (!id || !DATA.problems) { return null; }
    for (var i = 0; i < DATA.problems.length; i++) { if (DATA.problems[i].id === id) { return DATA.problems[i]; } }
    return null;
  }
  function criteriaTitle(problem, id) {
    if (!problem) { return id; }
    for (var i = 0; i < problem.criteria.length; i++) { if (problem.criteria[i].id === id) { return problem.criteria[i].title; } }
    return id;
  }
  function tsStamp() {
    var d = new Date();
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '-' + p(d.getHours()) + p(d.getMinutes());
  }
  function downloadBlob(filename, text, mime) {
    var blob = new Blob([text], { type: mime || 'text/plain;charset=utf-8' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { if (a.parentNode) { a.parentNode.removeChild(a); } URL.revokeObjectURL(url); }, 600);
  }

  // ------------------------------------------------------------------
  // 저장 / 민감값 차단
  // ------------------------------------------------------------------
  function saveBadge(text, cls) {
    var b = byId('badge-save');
    b.textContent = text;
    b.className = 'badge' + (cls ? ' ' + cls : '');
  }
  // STOP 래치 — 프로젝트 데이터(localStorage)가 아니라 같은 탭의 sessionStorage에만 둔다.
  // STOP 활성 중에는 localStorage 쓰기가 0건이며, 새로고침해도 같은 탭에서는 STOP 잠금이 유지된다.
  function readStopLatch() {
    try { return window.sessionStorage.getItem(STOP_LATCH_KEY) === '1'; } catch (e) { return false; }
  }
  function writeStopLatch(on) {
    try {
      if (on) { window.sessionStorage.setItem(STOP_LATCH_KEY, '1'); }
      else { window.sessionStorage.removeItem(STOP_LATCH_KEY); }
    } catch (e) { /* noop */ }
  }
  function clearPendingSave() {
    if (ui.saveTimer) { clearTimeout(ui.saveTimer); ui.saveTimer = null; }
  }
  function saveNow() {
    if (!project) { return false; }
    clearPendingSave();
    if (project.stop === true) {
      // S-01: STOP 활성 중에는 localStorage 쓰기를 0건으로 차단한다(fail-closed).
      saveBadge('저장 차단(STOP)', 'err');
      return false;
    }
    project.updatedAt = new Date().toISOString();
    var scan = C.scanSensitive(project);
    if (!scan.ok) {
      saveBadge('저장 차단(민감값)', 'err');
      setBanner('민감해 보이는 값이 감지되어 자동 저장을 멈췄습니다: ' + summarizeFindings(scan.findings) +
        ' — 합성(가상) 데이터만 입력해 주세요. 값을 지우면 다시 저장됩니다.', 'error');
      return false;
    }
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(project));
    } catch (e) {
      saveBadge('저장 실패', 'err');
      setBanner('브라우저 저장소에 저장하지 못했습니다: ' + (e && e.message ? e.message : ''), 'error');
      return false;
    }
    var d = new Date();
    function p(n) { return (n < 10 ? '0' : '') + n; }
    saveBadge('저장됨 ' + p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()), 'ok');
    var banner = byId('banner');
    if (!banner.hidden && banner.className.indexOf('error') >= 0 && banner.textContent.indexOf('민감') >= 0) { setBanner(''); }
    return true;
  }
  function scheduleSave() {
    if (project && project.stop === true) {
      clearPendingSave();
      saveBadge('저장 차단(STOP)', 'err');
      return;
    }
    clearPendingSave();
    ui.saveTimer = setTimeout(function () { ui.saveTimer = null; saveNow(); }, 250);
  }
  function touch() {
    if (!project) { return; }
    if (project.stop === true) { renderStepper(); return; }
    project.updatedAt = new Date().toISOString();
    renderStepper();
    scheduleSave();
  }

  // ------------------------------------------------------------------
  // 필드 바인딩 (정적 입력)
  // ------------------------------------------------------------------
  function bindField(id, getter, setter, maxLen) {
    var el = byId(id);
    if (!el) { return; }
    el.addEventListener('input', function () {
      if (project && project.stop === true) { syncFields(); return; }
      setter(clampText(el.value, maxLen));
      touch();
    });
    fieldBindings.push({ el: el, getter: getter });
  }
  function syncFields() {
    for (var i = 0; i < fieldBindings.length; i++) {
      var b = fieldBindings[i];
      var v = b.getter();
      b.el.value = (v === undefined || v === null) ? '' : String(v);
    }
  }

  // ------------------------------------------------------------------
  // 헤더 · 단계 표시
  // ------------------------------------------------------------------
  function renderHeader() {
    var loop = project.step8.loop;
    var status = byId('badge-status');
    if (!loop) {
      status.textContent = '미시작';
      status.className = 'badge';
    } else if (loop.status === C.STATUS.APPROVED) {
      status.textContent = '승인 완료(APPROVED)';
      status.className = 'badge ok';
    } else if (loop.status === C.STATUS.AWAITING_APPROVAL) {
      status.textContent = loop.recheckRequired ? '승인 대기(재확인 필요)' : '승인 대기(초안)';
      status.className = 'badge warn';
    } else if (loop.status === C.STATUS.RUNNING) {
      status.textContent = '반복 개선 중';
      status.className = 'badge';
    } else {
      status.textContent = loop.status;
      status.className = 'badge err';
    }
    var stop = byId('badge-stop');
    if (project.stop) {
      stop.textContent = 'STOP 켜짐(차단)';
      stop.className = 'badge err';
    } else {
      stop.textContent = 'STOP 꺼짐(데모)';
      stop.className = 'badge off';
    }
    var btnStop = byId('btn-stop');
    btnStop.textContent = project.stop ? 'STOP 해제(사용자 확인)' : '긴급 중지(STOP)';
    byId('badge-cost').textContent = '비용 0원';
  }

  function renderStepper() {
    var nav = byId('stepper');
    // 다시 그리면 버튼이 새로 만들어지므로, 단계 표시에 있던 키보드 초점 위치를 기억했다가 되돌린다.
    var focusedIdx = Array.prototype.indexOf.call(nav.children, document.activeElement);
    clear(nav);
    var list = C.stepStatusList(project);
    for (var i = 0; i < list.length; i++) {
      var s = list[i];
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = (s.ok ? 'done' : '') + (s.no === ui.step ? ' current' : '');
      if (s.no === ui.step) { btn.setAttribute('aria-current', 'step'); }
      var dot = mk('span', 'dot');
      dot.setAttribute('aria-hidden', 'true');
      btn.appendChild(dot);
      btn.appendChild(document.createTextNode(s.no + '. ' + s.title + (s.ok ? ' ✓' : '')));
      if (!s.ok) { btn.appendChild(mk('span', 'sr-only', ' (미완료)')); }
      btn.title = s.ok ? '완료' : ('미완료: ' + (s.firstError || ''));
      (function (no) { btn.addEventListener('click', function () { goStep(no); }); })(s.no);
      nav.appendChild(btn);
    }
    if (focusedIdx >= 0 && nav.children[focusedIdx]) { nav.children[focusedIdx].focus({ preventScroll: true }); }
  }

  // 단계 표시 키보드 이동: 초점만 옮기고, 단계 전환은 Enter/Space(버튼 기본 동작)로 한다.
  function onStepperKeydown(ev) {
    if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) { return; }
    var btns = byId('stepper').children;
    var idx = Array.prototype.indexOf.call(btns, document.activeElement);
    if (idx < 0) { return; }
    var next = -1;
    if (ev.key === 'ArrowRight') { next = (idx + 1) % btns.length; }
    else if (ev.key === 'ArrowLeft') { next = (idx - 1 + btns.length) % btns.length; }
    else if (ev.key === 'Home') { next = 0; }
    else if (ev.key === 'End') { next = btns.length - 1; }
    if (next < 0) { return; }
    ev.preventDefault();
    btns[next].focus();
  }

  // 사용자가 단계를 옮기면 새 단계 제목으로 초점을 보내 화면 낭독기·키보드 사용자가 위치를 알 수 있게 한다.
  function focusStepHeading() {
    var h = byId('h-step' + ui.step);
    if (h) { h.focus({ preventScroll: true }); }
  }
  function goStep(n) {
    setStep(n);
    focusStepHeading();
  }

  // 행 삭제 버튼은 다시 그려지며 사라진다. 초점이 문서 처음으로 튀지 않게 같은 목록의 이웃 삭제 버튼으로 옮긴다.
  var pendingDelete = null;
  function deleteButtons(box) {
    return Array.prototype.filter.call(box ? box.querySelectorAll('button') : [], function (b) { return b.textContent === '삭제'; });
  }
  function rememberDelete(ev) {
    var t = ev.target;
    pendingDelete = null;
    if (!t || t.tagName !== 'BUTTON' || t.textContent !== '삭제') { return; }
    var box = t.parentNode && t.parentNode.closest('[id]');
    if (box) { pendingDelete = { boxId: box.id, idx: deleteButtons(box).indexOf(t), btn: t }; }
  }
  function restoreDeleteFocus() {
    var p = pendingDelete;
    pendingDelete = null;
    if (!p || p.btn.isConnected) { return; }
    var rest = deleteButtons(byId(p.boxId));
    if (rest.length) { rest[Math.min(p.idx, rest.length - 1)].focus(); } else { focusStepHeading(); }
  }

  function setStep(n) {
    if (n < 1 || n > 9) { return; }
    ui.step = n;
    var panels = document.querySelectorAll('main .panel');
    for (var i = 0; i < panels.length; i++) {
      panels[i].hidden = Number(panels[i].getAttribute('data-step')) !== n;
    }
    renderAll();
    try { window.scrollTo(0, 0); } catch (e) { /* noop */ }
  }

  function renderAll() {
    releaseStopLock();
    renderHeader();
    renderStepper();
    renderStep1();
    renderStep2();
    renderStep3();
    renderStep4();
    renderStep5();
    renderStep6();
    renderStep7();
    renderStep8();
    renderStep9();
    applyStopLock();
  }

  // S-01: STOP 활성 시 단계 패널의 입력·버튼과 프로젝트를 바꾸는 헤더 버튼, 연동 슬롯(#integration-slot)의
  // 입력·버튼을 잠근다. STOP 해제 버튼(#btn-stop)·단계 이동(stepper)·접이식 <summary> 열람은 잠그지 않는다.
  var STOP_LOCK_ATTR = 'data-stop-lock';
  function stopLockNodes() {
    return document.querySelectorAll('main .panel input, main .panel textarea, main .panel select, main .panel button, #btn-new, #btn-example-p1, #btn-example-p2, #btn-example-p3, #btn-import, #file-import, #btn-export-json, #integration-slot input, #integration-slot textarea, #integration-slot select, #integration-slot button');
  }
  function releaseStopLock() {
    var nodes = stopLockNodes();
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (!el.hasAttribute(STOP_LOCK_ATTR)) { continue; }
      if (el.getAttribute(STOP_LOCK_ATTR) === '1') { el.disabled = false; }
      el.removeAttribute(STOP_LOCK_ATTR);
    }
    var mainEl = byId('main');
    if (mainEl) { mainEl.setAttribute('data-stop-locked', 'false'); }
  }
  function applyStopLock() {
    var locked = !!(project && project.stop === true);
    var mainEl = byId('main');
    if (!locked) {
      if (mainEl) { mainEl.setAttribute('data-stop-locked', 'false'); }
      return;
    }
    var nodes = stopLockNodes();
    for (var i = 0; i < nodes.length; i++) {
      var el = nodes[i];
      if (!el.disabled) {
        el.disabled = true;
        el.setAttribute(STOP_LOCK_ATTR, '1');
      } else if (!el.hasAttribute(STOP_LOCK_ATTR)) {
        el.setAttribute(STOP_LOCK_ATTR, '0');
      }
    }
    if (mainEl) { mainEl.setAttribute('data-stop-locked', 'true'); }
  }

  function stepErrors(no) {
    var r = C.validateStep(project, no);
    return r.errors.map(function (e) { return '- ' + e.message; }).join('\n');
  }
  function showStepErrorsIfNeeded(no) {
    var map = { 1: 's1-errors', 2: 's2-errors', 3: 's3-errors', 4: 's4-errors', 5: 's5-errors', 6: 's6-errors', 7: 's7-errors', 8: 's8-errors', 9: 's9-errors' };
    if (ui.showErrors[no] && map[no]) { err(map[no], stepErrors(no)); }
  }
  function tryNext(target) {
    var cur = ui.step;
    ui.showErrors[cur] = true;
    var r = C.validateStep(project, cur);
    if (!r.ok) {
      showStepErrorsIfNeeded(cur);
      var box = byId('s' + cur + '-errors');
      if (box) { box.focus(); }
      toast('현재 단계 입력을 확인해 주세요. (' + r.errors[0].message + ')');
      return;
    }
    goStep(target);
  }

  // ------------------------------------------------------------------
  // 1단계
  // ------------------------------------------------------------------
  function renderStep1() {
    var p = project.step1;
    var ul = byId('s1-evidence-list');
    clear(ul);
    for (var i = 0; i < p.evidence.length; i++) {
      var li = document.createElement('li');
      li.appendChild(mk('span', 'txt', p.evidence[i]));
      var del = mk('button', 'btn ghost small', '삭제');
      del.type = 'button';
      del.setAttribute('aria-label', '관찰 근거 ' + (i + 1) + ' 삭제');
      (function (idx) {
        del.addEventListener('click', function () {
          project.step1.evidence.splice(idx, 1);
          renderStep1(); touch(); renderStepper();
        });
      })(i);
      li.appendChild(del);
      ul.appendChild(li);
    }
    byId('s1-evidence-empty').hidden = p.evidence.length > 0;
    if (!ui.showErrors[1]) { err('s1-errors', ''); } else { err('s1-errors', stepErrors(1)); }
  }

  // ------------------------------------------------------------------
  // 2단계
  // ------------------------------------------------------------------
  function renderStep2() {
    if (!ui.showErrors[2]) { err('s2-errors', ''); } else { err('s2-errors', stepErrors(2)); }
  }

  // ------------------------------------------------------------------
  // 3단계
  // ------------------------------------------------------------------
  function invalidateIdeaResult() {
    project.step3.result = null;
    var box = byId('s3-result');
    clear(box);
    box.appendChild(mk('p', 'empty-state', '기준·가중치·점수가 바뀌었습니다. "가중 평가 계산"을 다시 눌러 주세요.'));
  }

  function renderStep3() {
    var s3 = project.step3;
    // 기준 표
    var tbody = byId('s3-criteria-body');
    clear(tbody);
    var wSum = 0;
    for (var i = 0; i < s3.criteria.length; i++) {
      (function (idx) {
        var c = s3.criteria[idx];
        var tr = document.createElement('tr');
        var td1 = document.createElement('td');
        var nameIn = document.createElement('input');
        nameIn.type = 'text'; nameIn.value = c.name || ''; nameIn.maxLength = 60;
        nameIn.setAttribute('aria-label', '평가 기준 ' + (idx + 1) + ' 이름');
        nameIn.addEventListener('input', function () { c.name = clampText(nameIn.value, 60); invalidateIdeaResult(); touch(); });
        td1.appendChild(nameIn);
        var td2 = document.createElement('td');
        var wIn = document.createElement('input');
        wIn.type = 'number'; wIn.min = '0.1'; wIn.step = '0.1'; wIn.value = c.weight === undefined ? '' : c.weight;
        wIn.setAttribute('aria-label', '평가 기준 ' + (idx + 1) + ' 가중치');
        wIn.addEventListener('input', function () { c.weight = wIn.value === '' ? '' : Number(wIn.value); invalidateIdeaResult(); touch(); });
        td2.appendChild(wIn);
        var td3 = document.createElement('td');
        var del = mk('button', 'btn ghost small cell-btn', '삭제');
        del.type = 'button';
        del.addEventListener('click', function () {
          if (project.step3.criteria.length <= 1) { toast('평가 기준은 최소 1개가 필요합니다.'); return; }
          project.step3.criteria.splice(idx, 1);
          invalidateIdeaResult(); renderStep3(); renderStepper(); touch();
        });
        td3.appendChild(del);
        tr.appendChild(td1); tr.appendChild(td2); tr.appendChild(td3);
        tbody.appendChild(tr);
      })(i);
      var wv = s3.criteria[i].weight;
      if (typeof wv === 'number' && isFinite(wv) && wv > 0) { wSum += wv; }
    }
    byId('s3-weight-sum').textContent = '가중치 합계: ' + (Math.round(wSum * 100) / 100) + ' (합계로 자동 정규화됩니다)';

    // 아이디어 카드
    var wrap = byId('s3-ideas');
    clear(wrap);
    for (var k = 0; k < 3; k++) {
      (function (idx) {
        var idea = s3.ideas[idx];
        var card = mk('div', 'idea-card');
        card.appendChild(mk('h4', null, '아이디어 ' + (idx + 1)));
        var tLab = mk('label', null, '제목 *'); tLab.setAttribute('for', 's3-idea-title-' + idea.id);
        card.appendChild(tLab);
        var tIn = document.createElement('input');
        tIn.type = 'text'; tIn.id = 's3-idea-title-' + idea.id; tIn.value = idea.title || ''; tIn.maxLength = 200; tIn.autocomplete = 'off';
        tIn.addEventListener('input', function () { idea.title = clampText(tIn.value, 200); touch(); });
        card.appendChild(tIn);
        var dLab = mk('label', null, '설명'); dLab.setAttribute('for', 's3-idea-desc-' + idea.id);
        dLab.style.marginTop = '8px';
        card.appendChild(dLab);
        var dIn = document.createElement('textarea');
        dIn.id = 's3-idea-desc-' + idea.id; dIn.rows = 2; dIn.maxLength = 500; dIn.value = idea.desc || '';
        dIn.addEventListener('input', function () { idea.desc = clampText(dIn.value, 500); touch(); });
        card.appendChild(dIn);
        var scores = mk('div', 'scores');
        scores.style.marginTop = '8px';
        for (var c = 0; c < s3.criteria.length; c++) {
          (function (crit) {
            var row = mk('div', 'score-row');
            var lab = mk('label', null, crit.name || '(기준)');
            lab.setAttribute('for', 's3-score-' + idea.id + '-' + crit.id);
            row.appendChild(lab);
            var sel = document.createElement('select');
            sel.id = 's3-score-' + idea.id + '-' + crit.id;
            var opt0 = document.createElement('option'); opt0.value = ''; opt0.textContent = '-'; sel.appendChild(opt0);
            for (var v = 1; v <= 5; v++) {
              var o = document.createElement('option'); o.value = String(v); o.textContent = String(v);
              if (String(idea.scores && idea.scores[crit.id]) === String(v)) { o.selected = true; }
              sel.appendChild(o);
            }
            sel.addEventListener('change', function () {
              if (!idea.scores) { idea.scores = {}; }
              idea.scores[crit.id] = sel.value === '' ? '' : Number(sel.value);
              invalidateIdeaResult(); touch();
            });
            row.appendChild(sel);
            scores.appendChild(row);
          })(s3.criteria[c]);
        }
        card.appendChild(scores);
        var chkRow = mk('label');
        chkRow.style.marginTop = '8px';
        chkRow.style.fontWeight = '500';
        var radio = document.createElement('input');
        radio.type = 'radio'; radio.name = 's3-chosen'; radio.value = idea.id;
        radio.checked = s3.chosenIdeaId === idea.id;
        radio.addEventListener('change', function () { if (radio.checked) { project.step3.chosenIdeaId = idea.id; touch(); renderStep3ResultOnly(); } });
        chkRow.appendChild(radio);
        chkRow.appendChild(document.createTextNode(' 이 아이디어를 선택'));
        card.appendChild(chkRow);
        wrap.appendChild(card);
      })(k);
    }

    // 결과
    renderStep3ResultOnly();
    if (!ui.showErrors[3]) { err('s3-errors', ui.lastCalcError || ''); } else { err('s3-errors', stepErrors(3)); }
  }

  function renderStep3ResultOnly() {
    var box = byId('s3-result');
    clear(box);
    var res = project.step3.result;
    if (!res) {
      box.appendChild(mk('p', 'empty-state', '아직 계산 결과가 없습니다. 기준·점수를 채우고 "가중 평가 계산"을 누르세요.'));
      return;
    }
    box.appendChild(mk('h3', null, '가중 평가 결과'));
    box.appendChild(mk('p', 'hint', '공식: ' + res.formula + ' · Σ가중치=' + res.totalWeight + ' · 최고: ' + res.winnerTitle + ' (' + res.winnerPercent + '점)' +
      (res.tie ? ' · 동점(먼저 만든 아이디어 우선)' : '')));
    var table = document.createElement('table');
    table.className = 'result-table';
    var thead = document.createElement('thead');
    var trh = document.createElement('tr');
    ['순위', '아이디어', '가중 점수(100점 환산)', '원점수/최대', '선택'].forEach(function (h) {
      var th = document.createElement('th'); th.scope = 'col'; th.textContent = h; trh.appendChild(th);
    });
    thead.appendChild(trh); table.appendChild(thead);
    var tb = document.createElement('tbody');
    var byRank = res.rows.slice().sort(function (a, b) { return a.rank - b.rank; });
    for (var i = 0; i < byRank.length; i++) {
      var r = byRank[i];
      var tr = document.createElement('tr');
      if (r.index === res.winnerIndex) { tr.className = 'win'; }
      var cells = [String(r.rank), r.title, r.percent + '점', r.rawScore + ' / ' + r.maxScore,
        (project.step3.chosenIdeaId === 'i' + (r.index + 1) ? '✔ 선택됨' : '')];
      for (var c = 0; c < cells.length; c++) {
        var td = document.createElement('td');
        if (r.index === res.winnerIndex) { td.className = 'win'; }
        td.textContent = cells[c];
        tr.appendChild(td);
      }
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    box.appendChild(table);
    for (var k = 0; k < res.rows.length; k++) {
      var row = res.rows[k];
      var line = row.breakdown.map(function (b) { return b.name + ' ' + b.weight + '×' + b.score + '=' + b.contrib; }).join(' + ');
      box.appendChild(mk('p', 'breakdown', '아이디어 ' + (row.index + 1) + ' "' + row.title + '": ' + line + ' → ' + row.rawScore + ' ÷ ' + row.maxScore + ' × 100 = ' + row.percent + '점'));
    }
  }

  function calcIdeas() {
    ui.lastCalcError = '';
    try {
      if (project.stop === true) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 가중 평가를 계산할 수 없습니다.'); }
      var res = C.evaluateIdeas(project.step3.criteria, project.step3.ideas);
      project.step3.result = res;
      if (!project.step3.chosenIdeaId) { project.step3.chosenIdeaId = 'i' + (res.winnerIndex + 1); }
      err('s3-errors', '');
      renderStep3();
      touch();
      toast('가중 평가를 계산했습니다. 최고: ' + res.winnerTitle + ' (' + res.winnerPercent + '점)');
    } catch (e) {
      ui.lastCalcError = e.message || String(e);
      project.step3.result = null;
      renderStep3ResultOnly();
      err('s3-errors', ui.lastCalcError);
    }
  }

  // ------------------------------------------------------------------
  // 4단계
  // ------------------------------------------------------------------
  function renderStep4() {
    var s4 = project.step4;
    var tb = byId('s4-similar-body'); clear(tb);
    for (var i = 0; i < s4.similar.length; i++) {
      (function (idx) {
        var item = s4.similar[idx];
        var tr = document.createElement('tr');
        ['name', 'what', 'difference'].forEach(function (field, fi) {
          var td = document.createElement('td');
          var inp = document.createElement(field === 'what' || field === 'difference' ? 'textarea' : 'input');
          if (inp.tagName === 'INPUT') { inp.type = 'text'; } else { inp.rows = 2; }
          inp.value = item[field] || ''; inp.maxLength = 500;
          inp.setAttribute('aria-label', '유사 서비스 ' + (idx + 1) + ' ' + ['이름', '제공 기능', '차이점'][fi]);
          inp.addEventListener('input', function () { item[field] = clampText(inp.value, 500); touch(); });
          td.appendChild(inp); tr.appendChild(td);
        });
        var tdD = document.createElement('td');
        var del = mk('button', 'btn ghost small cell-btn', '삭제'); del.type = 'button';
        del.addEventListener('click', function () { project.step4.similar.splice(idx, 1); renderStep4(); touch(); renderStepper(); });
        tdD.appendChild(del); tr.appendChild(tdD);
        tb.appendChild(tr);
      })(i);
    }
    byId('s4-similar-empty').hidden = s4.similar.length > 0;

    var ob = byId('s4-obj-body'); clear(ob);
    for (var j = 0; j < s4.objections.length; j++) {
      (function (idx) {
        var item = s4.objections[idx];
        var tr = document.createElement('tr');
        ['objection', 'response'].forEach(function (field, fi) {
          var td = document.createElement('td');
          var ta = document.createElement('textarea'); ta.rows = 2; ta.value = item[field] || ''; ta.maxLength = 500;
          ta.setAttribute('aria-label', '반론 ' + (idx + 1) + ' ' + [ '반론', '대응' ][fi]);
          ta.addEventListener('input', function () { item[field] = clampText(ta.value, 500); touch(); });
          td.appendChild(ta); tr.appendChild(td);
        });
        var tdD = document.createElement('td');
        var del = mk('button', 'btn ghost small cell-btn', '삭제'); del.type = 'button';
        del.addEventListener('click', function () { project.step4.objections.splice(idx, 1); renderStep4(); touch(); renderStepper(); });
        tdD.appendChild(del); tr.appendChild(tdD);
        ob.appendChild(tr);
      })(j);
    }
    byId('s4-obj-empty').hidden = s4.objections.length > 0;
    if (!ui.showErrors[4]) { err('s4-errors', ''); } else { err('s4-errors', stepErrors(4)); }
  }

  // ------------------------------------------------------------------
  // 5단계
  // ------------------------------------------------------------------
  function renderStep5() {
    var wrap = byId('s5-req-body');
    clear(wrap);
    var reqs = project.step5.requirements;
    for (var i = 0; i < reqs.length; i++) {
      (function (idx) {
        var item = reqs[idx];
        var card = mk('div', 'req-item');
        var head = mk('div', 'req-head');
        head.appendChild(mk('strong', null, '요구사항 ' + (idx + 1)));
        var del = mk('button', 'btn ghost small', '삭제'); del.type = 'button';
        del.addEventListener('click', function () { var unlinked = C.removeRequirement(project, idx); renderStep5(); touch(); renderStepper(); if (unlinked) { toast('요구사항을 지워 업무 배정 ' + unlinked + '건의 연결을 해제했습니다.'); } });
        head.appendChild(del);
        card.appendChild(head);
        var l1 = mk('label', null, '요구사항'); l1.setAttribute('for', 's5-req-text-' + idx);
        card.appendChild(l1);
        var t1 = document.createElement('input'); t1.type = 'text'; t1.id = 's5-req-text-' + idx; t1.maxLength = 500; t1.value = item.text || '';
        t1.addEventListener('input', function () { item.text = clampText(t1.value, 500); refreshAssignmentReqLabels(); touch(); });
        card.appendChild(t1);
        var l2 = mk('label', null, '수용기준 (측정 가능하게)'); l2.setAttribute('for', 's5-req-acc-' + idx);
        l2.style.marginTop = '8px';
        card.appendChild(l2);
        var t2 = document.createElement('textarea'); t2.id = 's5-req-acc-' + idx; t2.rows = 2; t2.maxLength = 500; t2.value = item.acceptance || '';
        t2.addEventListener('input', function () { item.acceptance = clampText(t2.value, 500); hideAssignmentPreview(); touch(); });
        card.appendChild(t2);
        wrap.appendChild(card);
      })(i);
    }
    byId('s5-req-empty').hidden = reqs.length > 0;
    renderAssignments();
    if (!ui.showErrors[5]) { err('s5-errors', ''); } else { err('s5-errors', stepErrors(5)); }
  }

  // AI 직원별 업무 배정 — 수동 협업 모드. AI 호출은 없고 규칙은 StudioCore가 강제한다.
  var CUSTOM_OWNER = 'custom:';
  function assignmentReqLabel(no) {
    var r = project.step5.requirements[no - 1];
    var text = (r && r.text) || '(내용 없음)';
    return '요구사항 ' + no + ' — ' + (text.length > 40 ? text.slice(0, 40) + '…' : text);
  }
  function refreshAssignmentReqLabels() {
    var opts = document.querySelectorAll('#s5-asg-body option[data-req-no]');
    for (var i = 0; i < opts.length; i++) { opts[i].textContent = assignmentReqLabel(Number(opts[i].value)); }
    hideAssignmentPreview();
  }
  function hideAssignmentPreview() {
    byId('s5-asg-preview-box').hidden = true;
    byId('s5-asg-preview').textContent = '';
  }
  function renderAssignmentWarnings() {
    var box = byId('s5-asg-warnings');
    clear(box);
    C.findSelfReviewWarnings(project).forEach(function (w) { box.appendChild(mk('p', 'warn-text', '경고: ' + w.message)); });
  }
  function assignmentOptions(sel, list, current) {
    list.forEach(function (x) {
      var o = mk('option', null, x.label); o.value = x.code; o.selected = x.code === current;
      sel.appendChild(o);
    });
  }
  function assignmentCell(grid, id, label, control) {
    var cell = mk('div');
    var lab = mk('label', null, label); lab.setAttribute('for', id);
    control.id = id;
    cell.appendChild(lab); cell.appendChild(control);
    grid.appendChild(cell);
    return cell;
  }
  function renderAssignments() {
    var body = byId('s5-asg-body');
    var list = project.step5.assignments;
    clear(body);
    err('s5-asg-errors', '');
    hideAssignmentPreview();
    byId('s5-asg-empty').hidden = list.length > 0;
    byId('s5-asg-count').textContent = '배정 ' + list.length + ' / ' + C.MAX_ASSIGNMENTS;
    for (var i = 0; i < list.length; i++) { body.appendChild(assignmentCard(i)); }
    renderAssignmentWarnings();
  }
  function assignmentCard(idx) {
    var row = project.step5.assignments[idx];
    var pre = 's5-asg-' + idx + '-';
    var errId = pre + 'errors';
    var card = mk('div', 'req-item asg-item');
    var head = mk('div', 'req-head');
    head.appendChild(mk('strong', null, '배정 ' + (idx + 1)));
    var del = mk('button', 'btn ghost small', '삭제'); del.type = 'button'; del.id = pre + 'delete';
    del.setAttribute('aria-label', '배정 ' + (idx + 1) + ' 삭제');
    del.addEventListener('click', function () {
      try { C.removeAssignment(project, idx); } catch (e) { err(errId, e.message); return; }
      renderAssignments(); touch();
    });
    head.appendChild(del);
    card.appendChild(head);

    // 규칙에 어긋나면 안내만 보이고 값은 바뀌지 않는다. 성공하면 true.
    function change(field, value) {
      try {
        var res = C.setAssignmentField(project, idx, field, value);
        statusSel.value = row.status;
        recheck.hidden = !row.recheckRequired;
        err(errId, res.statusReverted ? '증거를 지워 상태를 완료에서 대기로 되돌렸습니다.' : '');
        hideAssignmentPreview();
        renderAssignmentWarnings();
        touch();
        return true;
      } catch (e) {
        err(errId, e.message || String(e));
        return false;
      }
    }

    var grid = mk('div', 'asg-grid');
    var ownerSel = document.createElement('select');
    var none = mk('option', null, '담당을 고르세요'); none.value = ''; ownerSel.appendChild(none);
    var isPreset = false;
    C.ASSIGNMENT_OWNERS.forEach(function (o) {
      var opt = mk('option', null, o.name + ' — ' + o.duty); opt.value = o.name;
      if (o.name === row.owner) { opt.selected = true; isPreset = true; }
      ownerSel.appendChild(opt);
    });
    var customOpt = mk('option', null, '직접 입력'); customOpt.value = CUSTOM_OWNER; ownerSel.appendChild(customOpt);
    var ownerCell = assignmentCell(grid, pre + 'owner', '담당', ownerSel);
    var ownerIn = document.createElement('input');
    ownerIn.type = 'text'; ownerIn.id = pre + 'owner-custom'; ownerIn.maxLength = C.ASSIGNMENT_TEXT_LIMITS.owner;
    ownerIn.autocomplete = 'off'; ownerIn.placeholder = '담당 이름'; ownerIn.className = 'asg-custom';
    ownerIn.setAttribute('aria-label', '배정 ' + (idx + 1) + ' 담당 직접 입력');
    if (row.owner && !isPreset) { customOpt.selected = true; ownerIn.value = row.owner; } else { ownerIn.hidden = true; }
    ownerIn.addEventListener('input', function () { change('owner', ownerIn.value); });
    ownerCell.appendChild(ownerIn);

    var roleSel = document.createElement('select');
    assignmentOptions(roleSel, C.ASSIGNMENT_ROLES, row.role);
    roleSel.addEventListener('change', function () { if (!change('role', roleSel.value)) { roleSel.value = row.role; } });
    assignmentCell(grid, pre + 'role', '역할', roleSel);
    ownerSel.addEventListener('change', function () {
      var custom = ownerSel.value === CUSTOM_OWNER;
      ownerIn.hidden = !custom;
      ownerIn.value = '';
      change('owner', custom ? '' : ownerSel.value);
      C.ASSIGNMENT_OWNERS.forEach(function (o) {
        if (o.name === ownerSel.value && change('role', o.role)) { roleSel.value = o.role; }
      });
      if (custom) { ownerIn.focus(); }
    });

    var reqSel = document.createElement('select');
    var noReq = mk('option', null, '연결 안 함'); noReq.value = '0'; reqSel.appendChild(noReq);
    for (var r = 1; r <= project.step5.requirements.length; r++) {
      var ro = mk('option', null, assignmentReqLabel(r)); ro.value = String(r); ro.setAttribute('data-req-no', '1');
      ro.selected = row.requirementNo === r;
      reqSel.appendChild(ro);
    }
    reqSel.addEventListener('change', function () { if (!change('requirementNo', Number(reqSel.value))) { reqSel.value = String(row.requirementNo); } });
    assignmentCell(grid, pre + 'req', '연결할 요구사항 (선택)', reqSel);

    var statusSel = document.createElement('select');
    assignmentOptions(statusSel, C.ASSIGNMENT_STATUSES, row.status);
    statusSel.addEventListener('change', function () { if (!change('status', statusSel.value)) { statusSel.value = row.status; } });
    assignmentCell(grid, pre + 'status', '상태', statusSel);

    var taskIn = document.createElement('textarea');
    taskIn.rows = 2; taskIn.maxLength = C.ASSIGNMENT_TEXT_LIMITS.task; taskIn.value = row.task;
    taskIn.addEventListener('input', function () { change('task', taskIn.value); });
    assignmentCell(grid, pre + 'task', '할 일', taskIn).className = 'asg-wide';

    var evIn = document.createElement('textarea');
    evIn.rows = 2; evIn.maxLength = C.ASSIGNMENT_TEXT_LIMITS.evidence; evIn.value = row.evidence;
    evIn.placeholder = '파일 이름, SHA-256 해시 또는 링크';
    evIn.addEventListener('input', function () { change('evidence', evIn.value); });
    assignmentCell(grid, pre + 'evidence', '증거 (완료하려면 필수)', evIn).className = 'asg-wide';
    card.appendChild(grid);

    var recheck = mk('p', 'warn-text', '불러온 기록에 증거가 없어 완료를 대기로 되돌렸습니다. 증거를 적은 뒤 다시 완료로 바꾸세요.');
    recheck.id = pre + 'recheck';
    recheck.hidden = !row.recheckRequired;
    card.appendChild(recheck);
    var errBox = mk('div', 'errors'); errBox.id = errId; errBox.setAttribute('role', 'alert');
    card.appendChild(errBox);

    var actions = mk('div', 'row');
    var copyBtn = mk('button', 'btn small', '배정문 복사'); copyBtn.type = 'button'; copyBtn.id = pre + 'copy';
    copyBtn.addEventListener('click', function () { exportAssignment(idx, errId, true); });
    var dlBtn = mk('button', 'btn ghost small', '배정문 다운로드 (MD)'); dlBtn.type = 'button'; dlBtn.id = pre + 'download';
    dlBtn.addEventListener('click', function () { exportAssignment(idx, errId, false); });
    actions.appendChild(copyBtn); actions.appendChild(dlBtn);
    card.appendChild(actions);
    return card;
  }
  function copyText(text) {
    function legacyCopy() {
      var ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      return ok;
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, legacyCopy);
    }
    return Promise.resolve(legacyCopy());
  }
  function exportAssignment(idx, errId, copy) {
    err(errId, '');
    if (!guardExport(errId)) { return; }
    var md;
    try { md = C.buildAssignmentMd(project, idx); } catch (e) { err(errId, e.message || String(e)); return; }
    byId('s5-asg-preview-title').textContent = '배정 ' + (idx + 1) + ' 배정문';
    byId('s5-asg-preview').textContent = md;
    byId('s5-asg-preview-box').hidden = false;
    if (!copy) {
      downloadBlob('studio-mvp-01-assignment-' + (idx + 1) + '-' + tsStamp() + '.md', md, 'text/markdown;charset=utf-8');
      toast('배정문(MD)을 내보냈습니다. 담당에게 직접 전달하세요.');
      return;
    }
    copyText(md).then(function (ok) {
      if (ok) { toast('배정문을 복사했습니다. 담당에게 직접 붙여 넣어 전달하세요.'); }
      else { err(errId, '자동 복사가 막혔습니다. 아래 배정문을 직접 선택해 복사하세요.'); }
    });
  }
  // 불러온 데이터에서 신뢰하지 않고 되돌린 항목을 사용자에게 알린다.
  function assignmentRecheckNotice() {
    var nos = C.assignmentRecheckNumbers(project);
    return nos.length ? '증거 없이 완료로 적힌 업무 배정(' + nos.join(', ') + '번)을 대기로 되돌렸습니다 — 5단계에서 증거를 적고 다시 완료로 바꾸세요.' : '';
  }

  // ------------------------------------------------------------------
  // 6단계
  // ------------------------------------------------------------------
  // 12/21 리허설 회귀: 합성 시제품의 같은 문서 앵커(href="#...")는 sandbox srcdoc 프레임에서
  // 부모 index.html#... 로 내비게이션되어 미리보기 안에 앱이 다시 열린다.
  // 저장 산출물(artifact.html)은 그대로 두고, 미리보기 srcdoc 사본에만 앵커 클릭 가드를 넣는다.
  var PREVIEW_ANCHOR_GUARD = '<scr' + 'ipt>(function(){document.addEventListener("click",function(e){var t=e.target;' +
    'while(t&&t!==document){if(t.tagName==="A"){var h=t.getAttribute("href")||"";if(h.charAt(0)==="#"){e.preventDefault();}break;}t=t.parentNode;}' +
    '},true);})();</scr' + 'ipt>';
  // P3-D(RP-055): 미리보기 가드 삽입 위치는 "주석·script/style 등 raw-text 바깥의 마지막 실제 </body>"
  // (대소문자 무시). 수제/외부 artifact의 script 안 리터럴 "</body>"에 가드가 끼어들어 원본 스크립트를
  // 깨뜨리지 않게 한다. 실제 </body>가 없으면 끝에 append(가드 스크립트는 body 끝에서 실행된다).
  function findPreviewGuardIndex(html) {
    var n = html.length;
    var i = 0;
    var last = -1;
    function tagEnd(from) {
      var q = '';
      for (var j = from; j < n; j++) {
        var ch = html.charAt(j);
        if (q) { if (ch === q) { q = ''; } continue; }
        if (ch === '"' || ch === "'") { q = ch; continue; }
        if (ch === '>') { return j; }
      }
      return -1;
    }
    while (i < n) {
      var lt = html.indexOf('<', i);
      if (lt < 0) { break; }
      if (html.substr(lt, 4) === '<!--') {
        var ce = html.indexOf('-->', lt + 4);
        if (ce < 0) { break; }
        i = ce + 3; continue;
      }
      if (html.charAt(lt + 1) === '/') {
                if (/^<\/body\s*>/i.test(html.slice(lt, lt + 16))) { last = lt; }
        var ge = tagEnd(lt + 2);
        if (ge < 0) { break; }
        i = ge + 1; continue;
      }
      if (html.charAt(lt + 1) === '!' || html.charAt(lt + 1) === '?') {
        var pe = tagEnd(lt + 2);
        if (pe < 0) { break; }
        i = pe + 1; continue;
      }
      var nm = /^<([a-zA-Z][a-zA-Z0-9-]*)/.exec(html.slice(lt, lt + 40));
      if (!nm) { i = lt + 1; continue; }
      var tag = nm[1].toLowerCase();
      var gt = tagEnd(lt + nm[0].length);
      if (gt < 0) { break; }
      if (tag === 'script' || tag === 'style' || tag === 'textarea' || tag === 'title' || tag === 'noscript') {
                var closeRe = new RegExp('</' + tag + '\\s*>', 'ig');
        closeRe.lastIndex = gt + 1;
        var cm = closeRe.exec(html);
        if (!cm) { break; }
        i = cm.index + cm[0].length; continue;
      }
      i = gt + 1;
    }
    return last;
  }
  function previewSrcdoc(html) {
    if (typeof html !== 'string' || !html) { return html; }
    var at = findPreviewGuardIndex(html);
    return at >= 0 ? (html.slice(0, at) + PREVIEW_ANCHOR_GUARD + html.slice(at)) : (html + PREVIEW_ANCHOR_GUARD);
  }

  function renderStep6() {
    var s6 = project.step6;
    var problem = getProblem(s6.problemId);
    var info = byId('s6-source-info');
    clear(info);
    if (problem) {
      info.appendChild(mk('h3', null, problem.title));
      info.appendChild(mk('p', 'muted', '합성 문제 · QUALITY-02 루브릭 6기준 재사용 · 이 문제의 시제품은 가상 예시입니다.'));
      info.appendChild(mk('p', null, problem.statement));
      var chips = mk('p', 'chip-row');
      chips.appendChild(mk('span', 'muted', '현재 기능: '));
      var feats = s6.features || [];
      if (feats.length === 0) { chips.appendChild(mk('span', 'chip', '(기본 초안 — 아직 보강 없음)')); }
      for (var i = 0; i < feats.length; i++) {
        var chip = mk('span', 'chip', feats[i] + ' — ' + (problem.changeNotes[feats[i]] || ''));
        chips.appendChild(chip);
      }
      info.appendChild(chips);
    } else {
      info.appendChild(mk('h3', null, '사용자 정의 시제품'));
      info.appendChild(mk('p', 'muted', '아래 "간단 시제품 만들기"를 펼쳐 제목·입력 항목을 정하고 "시제품 생성"을 누르면 버튼·폼이 작동하는 로컬 HTML이 만들어집니다.'));
      if (s6.artifact && s6.artifact.html) {
        info.appendChild(mk('p', null, '현재 시제품 HTML: ' + s6.artifact.html.length + '자'));
      }
    }
    var html = (s6.artifact && s6.artifact.html) || '';
    var frame = byId('s6-preview');
    if (ui.lastHtml !== html) {
      ui.lastHtml = html;
      if (html) { frame.srcdoc = previewSrcdoc(html); } else { frame.removeAttribute('srcdoc'); }
    }

    // 커스텀 빌더 필드
    var fwrap = byId('s6c-fields');
    clear(fwrap);
    var c = s6.custom;
    byId('s6c-title').value = c.title || '';
    byId('s6c-intro').value = c.intro || '';
    byId('s6c-submit-label').value = c.submitLabel || '';
    byId('s6c-success').value = c.successMessage || '';
    for (var f = 0; f < ui.customFields.length; f++) {
      (function (idx) {
        var fld = ui.customFields[idx];
        var row = mk('div', 'custom-field-row');
        var lIn = document.createElement('input'); lIn.type = 'text'; lIn.placeholder = '항목 이름'; lIn.maxLength = 200; lIn.value = fld.label || '';
        lIn.setAttribute('aria-label', '입력 항목 ' + (idx + 1) + ' 이름');
        lIn.addEventListener('input', function () { fld.label = clampText(lIn.value, 200); touch(); });
        var tSel = document.createElement('select'); tSel.setAttribute('aria-label', '입력 항목 ' + (idx + 1) + ' 종류');
        C.FIELD_TYPES.forEach(function (t) {
          var o = document.createElement('option'); o.value = t; o.textContent = t;
          if ((fld.type || 'text') === t) { o.selected = true; }
          tSel.appendChild(o);
        });
        tSel.addEventListener('change', function () { fld.type = tSel.value; renderStep6(); touch(); });
        var reqWrap = mk('label', null); reqWrap.style.whiteSpace = 'nowrap';
        var reqCb = document.createElement('input'); reqCb.type = 'checkbox'; reqCb.checked = !!fld.required;
        reqCb.addEventListener('change', function () { fld.required = reqCb.checked; touch(); });
        reqWrap.appendChild(reqCb); reqWrap.appendChild(document.createTextNode(' 필수'));
        var oIn = document.createElement('input'); oIn.type = 'text'; oIn.placeholder = '선택지(쉼표로 구분, select/radio용)'; oIn.maxLength = 500; oIn.value = fld.optionsText || '';
        oIn.setAttribute('aria-label', '입력 항목 ' + (idx + 1) + ' 선택지');
        oIn.addEventListener('input', function () { fld.optionsText = clampText(oIn.value, 500); touch(); });
        var del = mk('button', 'btn ghost small', '삭제'); del.type = 'button';
        del.addEventListener('click', function () { ui.customFields.splice(idx, 1); syncCustomFields(); renderStep6(); touch(); });
        row.appendChild(lIn); row.appendChild(tSel); row.appendChild(reqWrap); row.appendChild(oIn); row.appendChild(del);
        fwrap.appendChild(row);
      })(f);
    }
    if (!ui.showErrors[6]) { err('s6-errors', ''); } else { err('s6-errors', stepErrors(6)); }
  }

  function syncCustomFields() {
    project.step6.custom.fields = ui.customFields.map(function (f) {
      return {
        label: f.label || '', type: f.type || 'text', required: !!f.required,
        options: String(f.optionsText || '').split(',').map(function (s) { return s.trim(); }).filter(Boolean)
      };
    });
  }

  function generateCustomPrototype() {
    err('s6c-errors', '');
    try {
      if (project.stop === true) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 시제품을 생성할 수 없습니다.'); }
      project.step6.custom.title = clampText(byId('s6c-title').value, 200);
      project.step6.custom.intro = clampText(byId('s6c-intro').value, 500);
      project.step6.custom.submitLabel = clampText(byId('s6c-submit-label').value, 60);
      project.step6.custom.successMessage = clampText(byId('s6c-success').value, 500);
      syncCustomFields();
      var cfg = C.normalizeCustomConfig(project.step6.custom);
      var html = C.composeCustomPrototype(project.step6.custom);
      var md = buildCustomMd(cfg);
      project.step6.problemId = '';
      project.step6.features = [];
      project.step6.artifactKey = 'custom';
      project.step6.artifact = { key: 'custom', html: html, md: md };
      if (!project.meta.title && cfg.title) { project.meta.title = cfg.title; }
      touch(); renderAll(); saveNow();
      toast('커스텀 시제품 HTML을 생성했습니다. (' + html.length + '자)');
    } catch (e) {
      err('s6c-errors', e.message || String(e));
    }
  }
  function buildCustomMd(cfg) {
    var L = ['# ' + cfg.title + ' (가상 시제품)', ''];
    if (cfg.intro) { L.push(cfg.intro); L.push(''); }
    L.push('## 입력 항목');
    for (var i = 0; i < cfg.fields.length; i++) {
      var f = cfg.fields[i];
      var extra = f.options.length ? (' — 선택지: ' + f.options.join(', ')) : '';
      L.push('- ' + f.label + ' (' + f.type + (f.required ? ', 필수' : ', 선택') + ')' + extra);
    }
    L.push('');
    L.push('## 동작');
    L.push('- 필수 항목이 비면 오류 안내와 함께 첫 오류 항목으로 포커스가 이동합니다.');
    L.push('- 제출 중에는 버튼이 비활성화되고, 성공하면 "' + cfg.successMessage + '" 안내가 표시됩니다.');
    L.push('- 외부 요청 없이 로컬에서만 동작합니다.');
    return L.join('\n') + '\n';
  }

  // ------------------------------------------------------------------
  // 7단계 (독립 검토)
  // ------------------------------------------------------------------
  function buildHandoffMd() {
    var problem = getProblem(project.step6.problemId);
    var title = (project.meta.title || project.step1.topic || '(제목 없음)');
    var L = [];
    L.push('# 독립 검토 인계서 — ' + title);
    L.push('');
    L.push('> 오프라인 수동 인계 명세입니다. AI 자동 호출·외부 전송은 없습니다. 합성(가상) 데이터만 다룹니다.');
    L.push('');
    L.push('## 역할');
    L.push('- 의뢰자(작성자): 1~6단계 산출물을 준비한 사람. 자기 채점을 하지 않습니다.');
    L.push('- 독립 검토자: 작성자와 분리된 사람(또는 다른 도구). 요구사항·수용기준으로 산출물을 평가하고 결함을 보고합니다. 승인 권한은 없습니다.');
    L.push('- 승인자: 사용자 본인. 검토 결과를 확인하고 이름을 밝혀 명시적으로 승인/거절합니다.');
    L.push('');
    L.push('## 입력 (검토자에게 전달)');
    L.push('- 2단계 HMW 문제정의: ' + (project.step2.statement || '(미작성)'));
    L.push('- 5단계 요구사항·수용기준: ' + (project.step5.requirements || []).length + '건 (원본에 포함)');
    L.push('- 6단계 시제품 HTML·설명 문서: 현재 버전 기능 집합 [' + ((project.step6.features || []).join(', ') || '없음') + ']');
    if (problem) { L.push('- 평가 기준(QUALITY-02 루브릭 6기준): ' + problem.criteria.map(function (c) { return c.id + '(' + c.severity + ')'; }).join(', ')); }
    L.push('');
    L.push('## 출력 (검토 결과 JSON 형식)');
    L.push('```json');
    L.push('{');
    L.push('  "reviewer": "검토자 역할·이름(가상 가능)",');
    L.push('  "score": 0,');
    L.push('  "passed": false,');
    L.push('  "defects": [');
    L.push('    {"criterionId": "기준ID", "severity": "critical|major|minor", "summary": "결함 요약", "hint": "수정 힌트"}');
    L.push('  ],');
    L.push('  "note": "검토 메모"');
    L.push('}');
    L.push('```');
    L.push('- 점수는 0~100. `passed=true`는 결함 0건이고 회귀(이전에 고친 결함 재발) 0건일 때만 유효합니다.');
    L.push('- 결함은 기준 ID 단위로 보고합니다.');
    L.push('');
    L.push('## 수용 테스트 체크리스트');
    L.push('- [ ] 오프라인 외부 요청 0건 (외부 URL·스크립트·이미지 없음)');
    L.push('- [ ] 버튼·폼이 실제로 작동하고 필수값 검증·성공/오류 안내가 보인다');
    L.push('- [ ] 빈 상태·오류 상태 안내가 있다');
    L.push('- [ ] 입력값이 HTML로 해석되지 않는다(XSS 이스케이프)');
    L.push('- [ ] 민감값(전화번호·이메일·토큰 등)이 없고 입력 시 저장·내보내기가 차단된다');
    L.push('- [ ] 요구사항별 수용기준을 만족한다');
    L.push('');
    L.push('## 승인 규칙');
    L.push('- 검토자는 승인하지 않습니다. PASS 판정이어도 상태는 항상 "승인 대기(AWAITING_APPROVAL)"입니다.');
    L.push('- 최종본 열람·내보내기는 승인자 이름이 있는 명시적 승인(APPROVED) 후에만 가능합니다.');
    L.push('- STOP이 켜져 있으면 승인·수정·내보내기는 모두 거부됩니다(fail-closed). STOP 중에는 입력·편집이 잠기고 저장은 0건입니다.');
    L.push('- 비용은 항상 0원이며, 0원을 넘는 비용 시도는 차단됩니다.');
    L.push('');
    return L.join('\n') + '\n';
  }

  function renderStep7() {
    // 인계 명세 요약 카드
    var box = byId('s7-handoff');
    clear(box);
    var problem = getProblem(project.step6.problemId);
    box.appendChild(mk('h3', null, '수동 인계 명세 (역할 · 입력/출력 · 수용 테스트 · 승인)'));
    var table = document.createElement('table');
    var tb = document.createElement('tbody');
    var rows = [
      ['역할', '의뢰자(작성자, 자기 채점 금지) / 독립 검토자(작성자와 분리, 승인 권한 없음) / 승인자(사용자 본인, 이름 명시)'],
      ['입력', 'HMW 문제정의 · 요구사항/수용기준 · 현재 시제품(HTML/설명) · 이전 라운드 결함 목록' + (problem ? ' · 평가 기준 ' + problem.criteria.length + '개' : '')],
      ['출력', '검토 결과 JSON: reviewer, score(0~100), passed, defects[{criterionId, severity, summary, hint}], note'],
      ['수용 테스트', '외부 요청 0 · 버튼/폼 실제 작동 · 빈 상태/오류 안내 · XSS 이스케이프 · 민감값 미포함/차단 · 요구사항별 수용기준 충족'],
      ['승인', 'PASS여도 자동 승인 없음 → 승인 대기(AWAITING_APPROVAL). 승인자 이름이 있는 명시적 승인 후에만 최종본 열람·내보내기. STOP 시 거부, 비용 0원 고정.']
    ];
    for (var i = 0; i < rows.length; i++) {
      var tr = document.createElement('tr');
      var th = document.createElement('th'); th.scope = 'row'; th.textContent = rows[i][0];
      var td = document.createElement('td'); td.textContent = rows[i][1];
      tr.appendChild(th); tr.appendChild(td); tb.appendChild(tr);
    }
    table.appendChild(tb); box.appendChild(table);
    box.appendChild(mk('p', 'muted', '이 앱은 외부로 아무것도 보내지 않습니다. 인계서 MD를 복사해 다른 사람/도구에 직접 전달하세요.'));

    // 결함 입력 행
    var dbody = byId('s7-defects-body');
    clear(dbody);
    for (var d = 0; d < ui.defects.length; d++) {
      (function (idx) {
        var item = ui.defects[idx];
        var tr = document.createElement('tr');
        var td1 = document.createElement('td');
        var idIn = document.createElement('input'); idIn.type = 'text'; idIn.value = item.criterionId || ''; idIn.maxLength = 60;
        idIn.setAttribute('aria-label', '결함 ' + (idx + 1) + ' 기준 ID');
        if (problem) {
          var listId = 's7-crit-list';
          idIn.setAttribute('list', listId);
        }
        idIn.addEventListener('input', function () { item.criterionId = clampText(idIn.value, 60); touch(); });
        td1.appendChild(idIn); tr.appendChild(td1);
        var td2 = document.createElement('td');
        var sel = document.createElement('select'); sel.setAttribute('aria-label', '결함 ' + (idx + 1) + ' 심각도');
        ['critical', 'major', 'minor'].forEach(function (sv) {
          var o = document.createElement('option'); o.value = sv; o.textContent = sv;
          if ((item.severity || 'major') === sv) { o.selected = true; }
          sel.appendChild(o);
        });
        sel.addEventListener('change', function () { item.severity = sel.value; touch(); });
        td2.appendChild(sel); tr.appendChild(td2);
        var td3 = document.createElement('td');
        var sumIn = document.createElement('input'); sumIn.type = 'text'; sumIn.value = item.summary || ''; sumIn.maxLength = 500;
        sumIn.setAttribute('aria-label', '결함 ' + (idx + 1) + ' 요약');
        sumIn.addEventListener('input', function () { item.summary = clampText(sumIn.value, 500); touch(); });
        td3.appendChild(sumIn); tr.appendChild(td3);
        var td4 = document.createElement('td');
        var hintIn = document.createElement('input'); hintIn.type = 'text'; hintIn.value = item.hint || ''; hintIn.maxLength = 500;
        hintIn.setAttribute('aria-label', '결함 ' + (idx + 1) + ' 수정 힌트');
        hintIn.addEventListener('input', function () { item.hint = clampText(hintIn.value, 500); touch(); });
        td4.appendChild(hintIn); tr.appendChild(td4);
        var td5 = document.createElement('td');
        var del = mk('button', 'btn ghost small cell-btn', '삭제'); del.type = 'button';
        del.addEventListener('click', function () { ui.defects.splice(idx, 1); renderStep7(); });
        td5.appendChild(del); tr.appendChild(td5);
        dbody.appendChild(tr);
      })(d);
    }
    byId('s7-defects-empty').hidden = ui.defects.length > 0;
    var critList = byId('s7-crit-list');
    if (critList) {
      clear(critList);
      if (problem) {
        problem.criteria.forEach(function (c) { var o = document.createElement('option'); o.value = c.id; o.label = c.title; critList.appendChild(o); });
      }
    }
    byId('s7-virtual-run').disabled = !problem;

    // 등록된 검토 기록
    var rl = byId('s7-reviews-list');
    clear(rl);
    var reviews = project.step7.reviews || [];
    if (reviews.length === 0) { rl.appendChild(mk('p', 'empty-state', '아직 등록된 검토 기록이 없습니다.')); }
    for (var r = 0; r < reviews.length; r++) {
      var rv = reviews[r];
      var item = mk('div');
      item.style.marginBottom = '10px';
      var head = mk('div', 'big', '검토 ' + (r + 1) + (rv.version ? ' (v' + rv.version + ')' : '') + ' — ' + (rv.reviewer || '(미기재)') +
        ' · 점수 ' + rv.score + ' · ' + (rv.passed ? 'PASS' : 'FAIL'));
      item.appendChild(head);
      var dl = document.createElement('ul');
      (rv.defects || []).forEach(function (df) {
        var li = document.createElement('li');
        li.textContent = '[' + df.severity + '] ' + df.criterionId + ' — ' + df.summary + (df.hint ? ' → ' + df.hint : '');
        dl.appendChild(li);
      });
      if ((rv.defects || []).length === 0) {
        var li0 = document.createElement('li'); li0.textContent = '결함 없음'; dl.appendChild(li0);
      }
      item.appendChild(dl);
      if (rv.note) { item.appendChild(mk('p', 'muted', '메모: ' + rv.note)); }
      rl.appendChild(item);
    }
    if (!ui.showErrors[7] && !ui.s7Error) { err('s7-errors', ''); }
  }

  function virtualRun() {
    err('s7-errors', '');
    if (project.stop === true) { err('s7-errors', 'STOP이 켜져 있어 가상 검토자를 실행할 수 없습니다.'); return; }
    var problem = getProblem(project.step6.problemId);
    if (!problem) { err('s7-errors', '가상 검토자는 합성 문제 3종에서만 동작합니다. 검토 결과를 직접 입력하세요.'); return; }
    var key = project.step6.artifactKey || '';
    var sub = problem.subsets[key];
    if (!sub) { err('s7-errors', '현재 기능 조합의 평가 데이터를 찾을 수 없습니다.'); return; }
    byId('s7-reviewer').value = '가상 검토자 (QUALITY-02 루브릭)';
    byId('s7-score').value = String(sub.eval.score);
    byId('s7-passed').checked = !!sub.eval.passed;
    ui.defects = sub.eval.defects.map(function (d) { return { criterionId: d.criterionId, severity: d.severity, summary: d.summary, hint: d.hint }; });
    renderStep7();
    toast('가상 검토자: 현재 버전 점수 ' + sub.eval.score + ', 결함 ' + sub.eval.defects.length + '건. "검토 결과 등록"을 누르세요.');
  }

  function snapshotArtifact() {
    var a = project.step6.artifact || {};
    return { key: project.step6.artifactKey || a.key || '', html: a.html || '', md: a.md || '' };
  }
  function restoreArtifactVersion(v) {
    var va = project.step8.versionArtifacts || {};
    var snap = va[String(v)];
    if (!snap) { return; }
    project.step6.artifactKey = snap.key || '';
    project.step6.artifact = { key: snap.key || '', html: snap.html || '', md: snap.md || '' };
    var problem = getProblem(project.step6.problemId);
    if (problem) { project.step6.features = snap.key ? snap.key.split('|') : []; }
  }

  function submitReview() {
    err('s7-errors', '');
    try {
      if (project.stop === true) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 검토 결과를 등록할 수 없습니다.'); }
      var reviewer = clampText(byId('s7-reviewer').value, 100).trim();
      if (!reviewer) { throw new C.StudioError('REVIEWER_REQUIRED', '검토자(역할·이름)를 입력해 주세요.'); }
      var defectsClean = [];
      for (var i = 0; i < ui.defects.length; i++) {
        var d = ui.defects[i];
        var cid = clampText(d.criterionId, 60).trim();
        var sum = clampText(d.summary, 500).trim();
        if (!cid && !sum) { continue; }
        if (!cid) { throw new C.StudioError('INVALID_DEFECT', '결함 ' + (i + 1) + '에 기준 ID를 입력해 주세요.'); }
        defectsClean.push({ criterionId: cid, severity: d.severity || 'major', summary: sum || (cid + ' 미충족'), hint: clampText(d.hint, 500).trim() });
      }
      var scoreVal = byId('s7-score').value;
      var evaluation = C.normalizeEvaluation({
        score: scoreVal === '' ? NaN : Number(scoreVal),
        passed: byId('s7-passed').checked,
        defects: defectsClean,
        notes: clampText(byId('s7-note').value, 500)
      });
      var loop = project.step8.loop;
      var version;
      var actionEvent = '';
      if (!loop) {
        var state = C.createLoop({});
        var res = C.startLoop(state, { evaluation: evaluation, artifactKey: project.step6.artifactKey || project.step6.problemId || 'custom', stopActive: project.stop });
        project.step8.loop = loop = state;
        version = 1;
        project.step8.versionArtifacts = project.step8.versionArtifacts || {};
        project.step8.versionArtifacts['1'] = snapshotArtifact();
        actionEvent = res.event;
      } else if (loop.status === C.STATUS.RUNNING && project.step8.pendingFix) {
        var pf = project.step8.pendingFix;
        version = loop.rounds.length + 1;
        var res2 = C.applyFix(loop, {
          claimedFixedIds: pf.claimedFixedIds, changes: pf.changes, evaluation: evaluation,
          artifactKey: pf.candidateKey || project.step6.artifactKey || 'custom', stopActive: project.stop
        });
        project.step8.versionArtifacts[String(version)] = snapshotArtifact();
        project.step8.pendingFix = null;
        actionEvent = res2.event;
        if (res2.event === 'rollback') { restoreArtifactVersion(loop.bestVersion); }
      } else {
        throw new C.StudioError('NO_PENDING', '지금은 검토 결과를 등록할 수 없습니다. 8단계에서 "수정 적용"으로 다음 버전을 준비하거나 반복 개선 상태를 확인하세요.');
      }
      project.step7.reviews.push({
        reviewer: reviewer, score: evaluation.score, passed: evaluation.passed,
        defects: evaluation.defects, note: evaluation.notes, ts: new Date().toISOString(), version: version
      });
      ui.defects = [];
      byId('s7-note').value = '';
      ui.s7Error = '';
      renderAll();
      touch();
      loop = project.step8.loop;
      if (loop.status === C.STATUS.AWAITING_APPROVAL) {
        toast('v' + loop.finalVersion + ' — ' + loop.outcome + ' 종료. 승인 대기 상태입니다. 8단계에서 승인하세요.');
        setStep(8);
      } else if (loop.status !== C.STATUS.RUNNING) {
        toast('상태: ' + loop.status + ' — 8단계를 확인하세요.');
        setStep(8);
      } else if (actionEvent === 'rollback') {
        toast('품질 악화·회귀가 감지되어 직전 최고 버전(v' + loop.bestVersion + ')으로 롤백했습니다.');
      } else {
        toast('v' + version + ' 평가가 기록되었습니다. 남은 결함 ' + loop.pendingDefectIds.length + '개.');
      }
    } catch (e) {
      ui.s7Error = e.message || String(e);
      err('s7-errors', ui.s7Error);
    }
  }

  // ------------------------------------------------------------------
  // 8단계 (반복 개선)
  // ------------------------------------------------------------------
  function renderStep8() {
    var loop = project.step8.loop;
    var statusBox = byId('s8-status');
    clear(statusBox);
    if (!loop) {
      statusBox.appendChild(mk('p', null, '아직 반복 개선이 시작되지 않았습니다. 7단계에서 v1 검토 결과를 등록하면 시작됩니다.'));
    } else {
      var head = mk('p', 'big', '상태: ' + loop.status + ' / 종료 사유: ' + (loop.outcome || '-') + (loop.approval ? (' / 승인: ' + (loop.approval.approved ? '승인(' + loop.approval.approver + ')' : '거절(' + loop.approval.approver + ')')) : ''));
      statusBox.appendChild(head);
      var grid = mk('div', 'status-grid');
      var cells = [
        ['실행 회차', loop.roundsRun + ' / ' + loop.policy.maxRounds],
        ['최고 버전', loop.bestVersion ? ('v' + loop.bestVersion) : '-'],
        ['최종 버전', loop.finalVersion !== null ? ('v' + loop.finalVersion) : '-'],
        ['확정 결함 수정', String(loop.defectsFixedTotal)],
        ['롤백', loop.rollbackCount + '회'],
        ['회귀 감지', loop.regressionCount + '건'],
        ['비용', loop.totalCostKrw + ' ' + loop.policy.currency],
        ['승인', loop.approval ? (loop.approval.approved ? '승인됨' : '거절됨') : (loop.status === C.STATUS.AWAITING_APPROVAL ? '대기' : '-')]
      ];
      for (var i = 0; i < cells.length; i++) {
        var cell = mk('div', 'cell');
        cell.appendChild(mk('span', 'k', cells[i][0]));
        cell.appendChild(mk('span', 'v', cells[i][1]));
        grid.appendChild(cell);
      }
      statusBox.appendChild(grid);
      if (loop.status === C.STATUS.AWAITING_APPROVAL) {
        if (loop.recheckRequired) {
          statusBox.appendChild(mk('p', 'warn-text', '불러온 승인은 신뢰하지 않아 승인 대기로 되돌렸습니다(L-05) — 승인자 이름을 다시 적어 승인 게이트를 재확인해야 최종본을 열 수 있습니다.'));
        }
        statusBox.appendChild(mk('p', 'warn-text', '승인 대기 — 승인 전에는 최종본 열람·내보내기가 허용되지 않습니다(초안 전용).'));
      } else if (loop.status === C.STATUS.APPROVED) {
        statusBox.appendChild(mk('p', 'pass', '승인 완료 — 최종본(v' + loop.finalVersion + ')을 내보낼 수 있습니다.'));
      } else if (loop.status === C.STATUS.HALTED_STOP) {
        statusBox.appendChild(mk('p', 'fail', 'STOP으로 중단되었습니다(fail-closed). STOP을 해제하기 전에는 진행·승인할 수 없습니다.'));
      } else if (loop.status === C.STATUS.HALTED_BUDGET) {
        statusBox.appendChild(mk('p', 'fail', '예산 초과로 중단되었습니다(비용 0원 고정).'));
      }
    }

    // 다음 버전 결함 선택
    var pend = byId('s8-pending');
    clear(pend);
    var btnApply = byId('s8-apply-fix');
    if (loop && loop.status === C.STATUS.RUNNING) {
      if (project.stop) {
        pend.appendChild(mk('p', 'fail', 'STOP이 켜져 있어 수정 적용이 차단됩니다.'));
        btnApply.disabled = true;
      } else if (project.step8.pendingFix) {
        btnApply.disabled = true;
        pend.appendChild(mk('p', 'warn-text', 'v' + (loop.rounds.length + 1) + ' 수정본이 준비되었습니다. 7단계에서 독립 검토 결과를 등록하세요.'));
        var ul0 = document.createElement('ul');
        project.step8.pendingFix.changes.forEach(function (c) { ul0.appendChild(mk('li', null, c)); });
        pend.appendChild(ul0);
      } else {
        btnApply.disabled = false;
        var problem = getProblem(project.step6.problemId);
        pend.appendChild(mk('p', 'hint', '이번 라운드에서 수정할 결함을 고르세요(우선순위 순, 1라운드 최대 ' + loop.policy.maxFixesPerRound + '개). 아래 선택이 v' + (loop.rounds.length + 1) + ' 수정본이 됩니다.'));
        var pdefs = loop.pendingDefectIds || [];
        if (pdefs.length === 0) { pend.appendChild(mk('p', 'empty-state', '수정할 결함이 없습니다.')); }
        for (var pd = 0; pd < pdefs.length; pd++) {
          var pid = pdefs[pd];
          var lab = mk('label', 'check-line');
          var cb = document.createElement('input');
          cb.type = 'checkbox'; cb.name = 's8-fix'; cb.value = pid; cb.checked = true;
          lab.appendChild(cb);
          lab.appendChild(document.createTextNode(' ' + pid + (problem ? ' (' + criteriaTitle(problem, pid) + ')' : '') ));
          pend.appendChild(lab);
        }
        var hiddenNote = mk('p', 'muted', problem ? '합성 문제: 선택한 결함의 기능이 추가된 시제품 HTML이 자동으로 만들어집니다.' : '사용자 정의 시제품: 6단계에서 시제품을 다시 생성·수정한 뒤 7단계에서 검토 결과를 등록하세요.');
        pend.appendChild(hiddenNote);
      }
    } else if (loop && loop.status !== C.STATUS.RUNNING) {
      btnApply.disabled = true;
      pend.appendChild(mk('p', 'muted', '반복 개선이 ' + loop.status + ' 상태입니다. 추가 수정 적용은 할 수 없습니다.'));
    } else {
      btnApply.disabled = true;
      pend.appendChild(mk('p', 'empty-state', '반복 개선이 시작되면 여기에 수정할 결함이 표시됩니다.'));
    }

    // 기록 표
    var tb = byId('s8-history'); clear(tb);
    var rounds = loop ? (loop.rounds || []) : [];
    for (var r = 0; r < rounds.length; r++) {
      var rec = rounds[r];
      var tr = document.createElement('tr');
      var vals = [
        'v' + rec.version,
        rec.producedBy,
        rec.requestedDefectIds.join(', ') || '-',
        String(rec.evaluation.score),
        rec.evaluation.defects.map(function (d) { return d.criterionId; }).join(', ') || '없음',
        rec.regressions.join(', ') || '없음',
        rec.rolledBack ? '예(직전 최고로 복귀)' : '아니오',
        rec.effectivePassed ? 'PASS' : 'FAIL'
      ];
      vals.forEach(function (v, idx) {
        var td = document.createElement('td');
        td.textContent = v;
        if (idx === 7) { td.className = rec.effectivePassed ? 'pass' : 'fail'; }
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    }
    byId('s8-history-empty').hidden = rounds.length > 0;

    var info = byId('s8-approval-info');
    clear(info);
    if (loop && loop.approval) {
      info.textContent = (loop.approval.approved ? '승인됨' : '거절됨') + ' — 승인자: ' + loop.approval.approver +
        ' / 시각: ' + loop.approval.decidedAt + (loop.approval.note ? ' / 메모: ' + loop.approval.note : '');
    } else if (loop && loop.status === C.STATUS.AWAITING_APPROVAL) {
      info.textContent = '승인 대기 중입니다. 승인자 이름을 입력하고 "승인" 또는 "거절"을 누르세요.';
    } else if (loop && loop.status === C.STATUS.HALTED_STOP) {
      info.textContent = 'STOP으로 중단되어 승인이 거부되었습니다(HALTED_STOP).';
    } else {
      info.textContent = '';
    }
    var btnFinal = byId('s8-download-final');
    btnFinal.disabled = !(loop && loop.status === C.STATUS.APPROVED && !project.stop);

    var btnAuto = byId('s8-auto-run');
    var prob = getProblem(project.step6.problemId);
    btnAuto.disabled = !(prob && (!loop || loop.status === C.STATUS.RUNNING) && !project.stop);

    if (!ui.showErrors[8] && !ui.s8Error) { err('s8-errors', ''); }
  }

  function applyFixAction() {
    err('s8-errors', '');
    ui.s8Error = '';
    try {
      var loop = project.step8.loop;
      if (!loop || loop.status !== C.STATUS.RUNNING) { throw new C.StudioError('NO_LOOP', '진행 중인 반복 개선이 없습니다.'); }
      if (project.step8.pendingFix) { throw new C.StudioError('PENDING', '이미 다음 버전이 준비되었습니다. 7단계에서 검토 결과를 등록하세요.'); }
      if (project.stop) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 수정 적용이 차단됩니다.'); }
      var checks = document.querySelectorAll('input[name="s8-fix"]:checked');
      var ids = [];
      for (var i = 0; i < checks.length; i++) { ids.push(checks[i].value); }
      if (ids.length === 0) { throw new C.StudioError('NO_DEFECT_SELECTED', '수정할 결함을 하나 이상 선택해 주세요.'); }
      if (ids.length > loop.policy.maxFixesPerRound) { throw new C.StudioError('TOO_MANY_FIXES', '이번 라운드 수정은 최대 ' + loop.policy.maxFixesPerRound + '개까지입니다.'); }
      var changes = [];
      var problem = getProblem(project.step6.problemId);
      var candidateKey = '';
      var candidateFeatures = [];
      var manual = clampText(byId('s8-changes').value, 500).trim();
      if (problem) {
        var feats = (project.step6.features || []).slice();
        ids.forEach(function (id) { if (feats.indexOf(id) < 0) { feats.push(id); } });
        candidateFeatures = problem.features.filter(function (f) { return feats.indexOf(f) >= 0; });
        candidateKey = candidateFeatures.join('|');
        if (!problem.subsets[candidateKey]) { throw new C.StudioError('NO_SUBSET', '해당 기능 조합의 시제품 데이터가 없습니다.'); }
        ids.forEach(function (id) { changes.push('[' + id + '] ' + (problem.changeNotes[id] || '수정')); });
        if (manual) { changes.push(manual); }
        project.step6.features = candidateFeatures;
        project.step6.artifactKey = candidateKey;
        project.step6.artifact = { key: candidateKey, html: problem.subsets[candidateKey].html, md: problem.subsets[candidateKey].md };
      } else {
        candidateKey = project.step6.artifactKey || 'custom';
        changes.push(manual || ('결함 수정: ' + ids.join(', ')));
      }
      project.step8.pendingFix = {
        requestedDefectIds: (loop.pendingDefectIds || []).slice(),
        claimedFixedIds: ids,
        changes: changes,
        candidateKey: candidateKey,
        candidateFeatures: candidateFeatures
      };
      byId('s8-changes').value = '';
      touch();
      renderAll();
      toast('v' + (loop.rounds.length + 1) + ' 수정본이 준비되었습니다. 7단계에서 독립 검토 결과를 등록하세요.');
      setStep(7);
    } catch (e) {
      ui.s8Error = e.message || String(e);
      err('s8-errors', ui.s8Error);
    }
  }

  function autoRunExample() {
    err('s8-errors', '');
    ui.s8Error = '';
    try {
      var problem = getProblem(project.step6.problemId);
      if (!problem) { throw new C.StudioError('NOT_SYNTHETIC', '자동 완주는 합성 문제 3종에서만 동작합니다.'); }
      if (project.stop) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 자동 완주를 실행할 수 없습니다.'); }
      var loop = project.step8.loop;
      var nowIso = new Date().toISOString();
      if (!loop) {
        loop = C.createLoop({});
        project.step8.loop = loop;
        var key0 = project.step6.artifactKey || '';
        var sub0 = problem.subsets[key0];
        if (!sub0) { throw new C.StudioError('NO_SUBSET', '초기 시제품 데이터를 찾을 수 없습니다.'); }
        C.startLoop(loop, { evaluation: sub0.eval, artifactKey: key0, stopActive: project.stop });
        project.step8.versionArtifacts['1'] = snapshotArtifact();
        project.step7.reviews.push({ reviewer: '가상 검토자 (QUALITY-02 루브릭)', score: sub0.eval.score, passed: sub0.eval.passed, defects: sub0.eval.defects, note: 'v1 자동 평가', ts: nowIso, version: 1 });
      } else if (loop.status === C.STATUS.RUNNING && project.step8.pendingFix) {
        project.step8.pendingFix = null;
        restoreArtifactVersion(loop.bestVersion || loop.rounds.length);
      }
      var guard = 0;
      while (loop.status === C.STATUS.RUNNING && guard < 6) {
        guard++;
        var ids = (loop.pendingDefectIds || []).slice();
        if (ids.length === 0) { throw new C.StudioError('NO_DEFECTS', '수정할 결함이 없는데 반복 개선이 진행 중입니다.'); }
        var feats = (project.step6.features || []).slice();
        ids.forEach(function (id) { if (feats.indexOf(id) < 0) { feats.push(id); } });
        var cf = problem.features.filter(function (f) { return feats.indexOf(f) >= 0; });
        var key = cf.join('|');
        var sub = problem.subsets[key];
        if (!sub) { throw new C.StudioError('NO_SUBSET', '기능 조합 데이터 없음: ' + key); }
        project.step6.features = cf;
        project.step6.artifactKey = key;
        project.step6.artifact = { key: key, html: sub.html, md: sub.md };
        var version = loop.rounds.length + 1;
        var changes = ids.map(function (id) { return '[' + id + '] ' + (problem.changeNotes[id] || '수정'); });
        var res = C.applyFix(loop, { claimedFixedIds: ids, changes: changes, evaluation: sub.eval, artifactKey: key, stopActive: project.stop });
        project.step8.versionArtifacts[String(version)] = snapshotArtifact();
        project.step7.reviews.push({ reviewer: '가상 검토자 (QUALITY-02 루브릭)', score: sub.eval.score, passed: sub.eval.passed, defects: sub.eval.defects, note: 'v' + version + ' 자동 평가', ts: new Date().toISOString(), version: version });
        if (res.event === 'rollback') { restoreArtifactVersion(loop.bestVersion); }
      }
      project.step8.pendingFix = null;
      touch();
      renderAll();
      saveNow();
      toast('자동 완주: ' + loop.roundsRun + '라운드 / 종료 ' + loop.outcome + ' / 최종 v' + loop.finalVersion + ' / 상태 ' + loop.status + ' / 비용 ' + loop.totalCostKrw + '원');
    } catch (e) {
      ui.s8Error = e.message || String(e);
      err('s8-errors', ui.s8Error);
    }
  }

  function decideApproval(flag) {
    err('s8-errors', '');
    ui.s8Error = '';
    try {
      var loop = project.step8.loop;
      if (!loop) { throw new C.StudioError('NO_LOOP', '반복 개선 기록이 없습니다.'); }
      var approver = clampText(byId('s8-approver').value, 100).trim();
      var r = C.decideApproval(loop, {
        approved: flag, approver: approver, note: clampText(byId('s8-note').value, 500), stopActive: project.stop
      });
      if (loop) { loop.recheckRequired = false; }
      if (r.halted) { toast('STOP이 켜져 있어 승인이 거부되고 HALTED_STOP로 중단되었습니다.'); }
      else { toast(flag ? '승인되었습니다 (승인자: ' + loop.approval.approver + ')' : '거절되었습니다.'); }
      touch();
      renderAll();
      saveNow();
    } catch (e) {
      ui.s8Error = e.message || String(e);
      err('s8-errors', ui.s8Error);
    }
  }

  function downloadFinal() {
    err('s8-errors', '');
    try {
      var loop = project.step8.loop;
      if (project.stop) { throw new C.StudioError('STOP_ACTIVE', 'STOP이 켜져 있어 내보낼 수 없습니다.'); }
      var v = C.requireApproved(loop);
      if (!guardExport('s8-errors')) { return; }
      var va = project.step8.versionArtifacts || {};
      var snap = va[String(v)] || snapshotArtifact();
      if (!snap.html) { throw new C.StudioError('NO_ARTIFACT', '최종 시제품 HTML이 없습니다.'); }
      downloadBlob('studio-mvp-01-final-v' + v + '-' + tsStamp() + '.html', snap.html, 'text/html;charset=utf-8');
      toast('승인된 최종본(v' + v + ') HTML을 내보냈습니다.');
    } catch (e) {
      ui.s8Error = e.message || String(e);
      err('s8-errors', ui.s8Error);
    }
  }

  // ------------------------------------------------------------------
  // 9단계 (내보내기)
  // ------------------------------------------------------------------
  function renderStep9() {
    var box = byId('s9-status');
    clear(box);
    box.appendChild(mk('p', 'big', '현재 상태: ' + C.exportStatusLabel(project)));
    box.appendChild(mk('p', 'muted', '비용 0원 · 오프라인 · 외부 요청 0건 · 합성 데이터 전용' + (project.stop ? ' · STOP 켜짐(내보내기 차단)' : '')));
    if (project.step9.lastExportAt) { box.appendChild(mk('p', 'muted', '마지막 JSON 내보내기: ' + project.step9.lastExportAt)); }
    byId('s9-summary-md').textContent = C.buildSummaryMd(project);
    var stop = !!project.stop;
    ['s9-download-summary-md', 's9-download-summary-html', 's9-download-source-md', 's9-download-record-json'].forEach(function (id) {
      byId(id).disabled = stop;
    });
    if (!ui.showErrors[9]) { err('s9-errors', ''); } else { err('s9-errors', stepErrors(9)); }
  }

  function guardExport(errId) {
    if (project.stop) {
      var msgStop = 'STOP이 켜져 있어 저장·내보내기가 차단됩니다.';
      if (errId) { err(errId, msgStop); } else { setBanner(msgStop, 'error'); }
      return false;
    }
    var scan = C.scanSensitive(project);
    if (!scan.ok) {
      var msg = '민감해 보이는 값이 감지되어 내보내기를 막았습니다: ' + summarizeFindings(scan.findings);
      if (errId) { err(errId, msg); } else { setBanner(msg, 'error'); }
      return false;
    }
    return true;
  }

  function exportJson() {
    if (!guardExport('s9-errors')) { return; }
    var record = C.buildRecord(project);
    project.step9.lastExportAt = record.exportedAt;
    touch();
    renderStep9();
    downloadBlob('studio-mvp-01-record-' + tsStamp() + '.json', JSON.stringify(record, null, 2), 'application/json;charset=utf-8');
    toast('JSON 기록을 내보냈습니다. (승인 전이면 status가 APPROVED가 아닙니다)');
  }
  function exportSummaryMd() {
    if (!guardExport('s9-errors')) { return; }
    downloadBlob('studio-mvp-01-summary-' + tsStamp() + '.md', C.buildSummaryMd(project), 'text/markdown;charset=utf-8');
    toast('발표용 요약(MD)을 내보냈습니다.');
  }
  function exportSummaryHtml() {
    if (!guardExport('s9-errors')) { return; }
    downloadBlob('studio-mvp-01-summary-' + tsStamp() + '.html', C.buildSummaryHtml(project), 'text/html;charset=utf-8');
    toast('발표용 요약(HTML)을 내보냈습니다.');
  }
  function exportSourceMd() {
    if (!guardExport('s9-errors')) { return; }
    downloadBlob('studio-mvp-01-source-' + tsStamp() + '.md', C.buildSourceMd(project), 'text/markdown;charset=utf-8');
    toast('편집 가능한 원본(MD)을 내보냈습니다.');
  }
  function exportArtifactHtml() {
    try {
      if (!guardExport('s6-errors')) { return; }
      var a = project.step6.artifact || {};
      if (!a.html) { throw new C.StudioError('NO_ARTIFACT', '다운로드할 시제품 HTML이 없습니다.'); }
      var loop = project.step8.loop;
      var tag = (loop && loop.status === C.STATUS.APPROVED) ? 'approved' : 'draft';
      downloadBlob('studio-mvp-01-prototype-' + tag + '-' + tsStamp() + '.html', a.html, 'text/html;charset=utf-8');
      toast('시제품 HTML(' + (tag === 'approved' ? '승인본' : '초안') + ')을 내보냈습니다.');
    } catch (e) { err('s6-errors', e.message || String(e)); }
  }
  function exportArtifactMd() {
    try {
      if (!guardExport('s6-errors')) { return; }
      var a = project.step6.artifact || {};
      if (!a.md) { throw new C.StudioError('NO_ARTIFACT', '다운로드할 시제품 설명 MD가 없습니다.'); }
      downloadBlob('studio-mvp-01-prototype-' + tsStamp() + '.md', a.md, 'text/markdown;charset=utf-8');
      toast('시제품 설명 MD를 내보냈습니다.');
    } catch (e) { err('s6-errors', e.message || String(e)); }
  }

  // ------------------------------------------------------------------
  // 예제 불러오기 / 새 프로젝트 / 가져오기
  // ------------------------------------------------------------------
  function loadExample(problemId) {
    if (project && project.stop === true) { setBanner('STOP이 켜져 있어 예제를 불러올 수 없습니다. 먼저 STOP을 해제하세요.', 'error'); return; }
    var problem = getProblem(problemId);
    var sc = SCEN[problemId];
    if (!problem || !sc) { setBanner('예제 데이터를 찾을 수 없습니다: ' + problemId, 'error'); return; }
    var p = C.createEmptyProject();
    p.meta = { title: sc.meta.title, author: sc.meta.author, syntheticOnly: true };
    p.step1 = JSON.parse(JSON.stringify(sc.step1));
    p.step2 = JSON.parse(JSON.stringify(sc.step2));
    p.step3.criteria = JSON.parse(JSON.stringify(sc.step3.criteria));
    p.step3.ideas = JSON.parse(JSON.stringify(sc.step3.ideas));
    var res = C.evaluateIdeas(p.step3.criteria, p.step3.ideas);
    p.step3.result = res;
    p.step3.chosenIdeaId = 'i' + (res.winnerIndex + 1);
    p.step4 = JSON.parse(JSON.stringify(sc.step4));
    p.step5 = JSON.parse(JSON.stringify(sc.step5));
    p.step5.assignments = [];
    p.step6.problemId = problemId;
    p.step6.features = [];
    p.step6.artifactKey = '';
    p.step6.artifact = { key: '', html: problem.subsets[''].html, md: problem.subsets[''].md };
    project = p;
    ui.defects = [];
    ui.customFields = [];
    ui.showErrors = {};
    ui.s7Error = '';
    ui.s8Error = '';
    ui.lastCalcError = '';
    ui.lastHtml = '';
    syncFields();
    touch();
    renderAll();
    saveNow();
    setStep(1);
    toast(sc.roleLabel + ' — "' + problem.title + '" 예제를 불러왔습니다. (기존 내용이 있었다면 덮어썼습니다)');
  }

  function newProject() {
    if (project && project.stop === true) { setBanner('STOP이 켜져 있어 새 프로젝트로 바꿀 수 없습니다. 먼저 STOP을 해제하세요.', 'error'); return; }
    project = C.createEmptyProject();
    ui.defects = [];
    ui.customFields = [{ label: '', type: 'text', required: true, optionsText: '' }];
    ui.showErrors = {};
    ui.s7Error = '';
    ui.s8Error = '';
    ui.lastHtml = '';
    syncFields();
    touch();
    renderAll();
    saveNow();
    setStep(1);
    toast('새 프로젝트를 시작했습니다.');
  }

  function importFile(file) {
    if (project && project.stop === true) {
      var stoppedMsg = 'STOP이 켜져 있어 JSON 불러오기를 차단했습니다. 먼저 STOP을 해제하세요.';
      setBanner(stoppedMsg, 'error');
      err('s9-errors', stoppedMsg);
      return;
    }
    if (!file) { return; }
    if (typeof file.size === 'number' && file.size > MAX_IMPORT_FILE_BYTES) {
      var tooBigMsg = 'JSON 파일이 너무 큽니다(최대 1MB). 기존 내용을 유지합니다.';
      setBanner(tooBigMsg, 'error');
      err('s9-errors', tooBigMsg);
      return;
    }
    var reader = new FileReader();
    reader.onload = function () {
      var prevProject = project;
      var prevUi = {
        defects: ui.defects, customFields: ui.customFields, showErrors: ui.showErrors,
        s7Error: ui.s7Error, s8Error: ui.s8Error, lastCalcError: ui.lastCalcError, lastHtml: ui.lastHtml
      };
      try {
        var parsed = JSON.parse(String(reader.result));
        var candidate = (parsed && parsed.project && parsed.project.schema) ? parsed.project : parsed;
        var normalized = C.normalizeProject(candidate);
        var scan = C.scanSensitive(normalized);
        if (!scan.ok) {
          throw new C.StudioError('SENSITIVE_BLOCKED', '민감해 보이는 값이 들어 있어 불러오기를 막았습니다: ' + summarizeFindings(scan.findings));
        }
        // 트랜잭션(L-04): 렌더까지 성공했을 때만 새 프로젝트로 확정한다.
        // 중간에 실패하면 메모리 상태·화면을 이전 프로젝트로 되돌리고 localStorage는 건드리지 않는다.
        try {
          project = normalized;
          ui.defects = [];
          ui.customFields = ((project.step6.custom && project.step6.custom.fields) || []).map(function (f) {
            return { label: f.label || '', type: f.type || 'text', required: !!f.required, optionsText: (f.options || []).join(', ') };
          });
          if (!ui.customFields.length) { ui.customFields = [{ label: '', type: 'text', required: true, optionsText: '' }]; }
          ui.showErrors = {};
          ui.s7Error = '';
          ui.s8Error = '';
          ui.lastCalcError = '';
          ui.lastHtml = '';
          syncFields();
          renderAll();
        } catch (renderErr) {
          project = prevProject;
          ui.defects = prevUi.defects;
          ui.customFields = prevUi.customFields;
          ui.showErrors = prevUi.showErrors;
          ui.s7Error = prevUi.s7Error;
          ui.s8Error = prevUi.s8Error;
          ui.lastCalcError = prevUi.lastCalcError;
          ui.lastHtml = '';
          try { syncFields(); renderAll(); } catch (e2) { /* noop */ }
          throw renderErr;
        }
        saveNow();
        setStep(1);
        setBanner('');
        var recheck = !!(project.step8 && project.step8.loop && project.step8.loop.recheckRequired);
        var asgNotice = assignmentRecheckNotice();
        if (recheck || asgNotice) {
          var notice = !recheck ? '' : '가져온 프로젝트의 승인 상태는 신뢰하지 않아 승인 대기로 되돌렸습니다 — 8단계에서 승인자 이름을 다시 적어 승인 게이트를 재확인하세요.';
          notice = [notice, asgNotice].filter(Boolean).join(' / ');
          setBanner(notice, 'info');
          toast('JSON에서 프로젝트를 복구했습니다. ' + notice);
        } else {
          toast('JSON에서 프로젝트를 복구했습니다.');
        }
      } catch (e) {
        var m = 'JSON 불러오기 실패 — 기존 내용을 유지합니다. ' + (e && e.message ? e.message : String(e));
        setBanner(m, 'error');
        err('s9-errors', m);
      }
    };
    reader.onerror = function () { setBanner('파일을 읽지 못했습니다.', 'error'); };
    reader.readAsText(file);
  }

  function toggleStop() {
    project.stop = !project.stop;
    if (project.stop) {
      clearPendingSave();
      var loop = project.step8.loop;
      if (loop && loop.status === C.STATUS.RUNNING) { C.haltByStop(loop, 'stop_manual'); }
      writeStopLatch(true);
      setBanner('긴급 중지(STOP) 활성 — 입력·편집을 잠그고 수정·승인·저장(localStorage 쓰기 0건)·내보내기를 차단합니다(fail-closed). "STOP 해제(사용자 확인)"을 누르면 다시 편집·저장됩니다.', 'error');
      renderAll();
      saveBadge('저장 차단(STOP)', 'err');
    } else {
      writeStopLatch(false);
      setBanner('STOP을 해제했습니다(로컬 데모). 연구소 전역 STOP=TRUE 상태는 이 앱이 바꾸지 않습니다.', 'info');
      touch();
      renderAll();
      saveNow();
    }
  }

  // ------------------------------------------------------------------
  // 연동 슬롯 (DRAFT · 오프라인 모의) — STUDIO-MVP-03 스킬 카드 6종 / STUDIO-MVP-04 MOCK adapter
  // 모든 표시는 textContent·DOM API만 사용한다(innerHTML 미사용). 외부 호출 0건.
  // ------------------------------------------------------------------
  function slotErr(message) {
    var el = byId('slot-skill-errors');
    if (el) { el.textContent = message || ''; }
  }
  function slotStatus(message) {
    var el = byId('slot-skill-status');
    if (el) { el.textContent = message || ''; }
  }
  function renderSlotSkillCards() {
    var ul = byId('slot-skill-list');
    if (!ul) { return; }
    clear(ul);
    if (!slot.bundle) { return; }
    var label = SI ? SI.DRAFT_LABEL : 'DRAFT (SYNTHETIC)';
    var cards = slot.bundle.cards || [];
    for (var i = 0; i < cards.length; i++) {
      var c = cards[i];
      var li = document.createElement('li');
      li.appendChild(mk('span', 'txt', c.title + ' — ' + label +
        ' · 대상 단계: ' + (c.steps || []).join(', ') + '단계 · id: ' + c.id));
      ul.appendChild(li);
    }
    var src = byId('slot-skill-source');
    if (src) {
      src.textContent = '현재 번들: ' + slot.bundleSource + ' · ' + (slot.bundle.title || '') +
        ' · ' + label + ' — 운영 승격 불가';
    }
  }
  function resetSlotBundle() {
    slot.bundle = SI.getDefaultSkillBundle();
    slot.bundleSource = '기본 내장 샘플';
    renderSlotSkillCards();
    slotStatus('기본 내장 샘플 · ' + SI.DRAFT_LABEL + ' — 운영 승격 불가');
    slotErr('');
  }
  function applySlotSkillCard() {
    slotErr('');
    if (project && project.stop === true) {
      slotErr('STOP이 켜져 있어 스킬 카드 적용이 차단됩니다. 먼저 STOP을 해제하세요.');
      return;
    }
    try {
      var stepNo = Number(byId('slot-skill-step').value);
      var res = SI.applySkillCardToStep(slot.bundle, stepNo);
      if (!res.ok) {
        slotErr('스킬 카드 적용 실패(' + res.code + '): ' + (res.errors || []).join(' '));
        return;
      }
      byId('slot-skill-output').textContent = res.handoffText;
      slotStatus('적용됨: ' + res.card.title + ' · ' + res.label + ' · 운영 승격 불가 · 외부 호출 0건');
    } catch (e) {
      slotErr(e && e.message ? e.message : String(e));
    }
  }
  function importSlotSkillFile(file) {
    slotErr('');
    if (project && project.stop === true) {
      slotErr('STOP이 켜져 있어 스킬 카드 번들 가져오기가 차단됩니다. 먼저 STOP을 해제하세요.');
      return;
    }
    if (!file) { return; }
    if (typeof file.size === 'number' && file.size > MAX_IMPORT_FILE_BYTES) {
      slotErr('스킬 카드 번들 파일이 너무 큽니다(최대 1MB).');
      return;
    }
    var reader = new FileReader();
    reader.onload = function () {
      try {
        var text = String(reader.result);
        var lower = String(file.name || '').toLowerCase();
        var fmt = (lower.indexOf('.json') >= 0) ? 'json' : ((lower.indexOf('.md') >= 0) ? 'md' : undefined);
        var parsed = SI.parseSkillCardBundleText(text, fmt);
        if (!parsed.ok) {
          slotErr('스킬 카드 번들 가져오기 거부(' + parsed.code + '): ' + (parsed.errors || []).join(' '));
          return;
        }
        slot.bundle = parsed.bundle;
        slot.bundleSource = '가져온 파일 ' + (file.name || '');
        renderSlotSkillCards();
        var warns = (parsed.validation && parsed.validation.warnings) || [];
        slotStatus('가져옴 · ' + SI.DRAFT_LABEL + ' — 운영 승격 불가 · 외부 호출 0건' +
          (warns.length ? ' · 확인 필요 ' + warns.length + '건: ' + warns.join(' ') : ''));
      } catch (e) {
        slotErr('스킬 카드 번들 가져오기 실패: ' + (e && e.message ? e.message : String(e)));
      }
    };
    reader.onerror = function () { slotErr('스킬 카드 파일을 읽지 못했습니다.'); };
    reader.readAsText(file);
  }
  function renderSlotAdapters() {
    var body = byId('slot-adapter-body');
    if (!body) { return; }
    clear(body);
    var tools = SI.MOCK_TOOLS;
    for (var i = 0; i < tools.length; i++) {
      (function (tool) {
        var tr = document.createElement('tr');
        var td1 = document.createElement('td');
        td1.appendChild(mk('strong', null, tool.name));
        td1.appendChild(mk('div', 'muted', tool.category));
        if (tool.purpose) { td1.appendChild(mk('div', 'muted', tool.purpose)); }
        tr.appendChild(td1);

        var td2 = document.createElement('td');
        var sel = document.createElement('select');
        sel.setAttribute('aria-label', tool.name + ' 모의 상태 선택');
        sel.id = 'slot-adapter-state-' + tool.id;
        for (var s = 0; s < SI.MOCK_ADAPTER_STATE_ORDER.length; s++) {
          var code = SI.MOCK_ADAPTER_STATE_ORDER[s];
          var meta = SI.MOCK_ADAPTER_STATES[code];
          var o = document.createElement('option');
          o.value = code;
          o.textContent = code + ' — ' + meta.label;
          if ((slot.adapterStates[tool.id] || tool.initialState) === code) { o.selected = true; }
          sel.appendChild(o);
        }
        sel.addEventListener('change', function () { slot.adapterStates[tool.id] = sel.value; });
        td2.appendChild(sel);
        tr.appendChild(td2);

        var td3 = document.createElement('td');
        var gateBtn = mk('button', 'btn small', '게이트 확인');
        gateBtn.type = 'button';
        gateBtn.id = 'slot-adapter-gate-' + tool.id;
        gateBtn.addEventListener('click', function () { runSlotGate(tool.id); });
        var transBtn = mk('button', 'btn ghost small', '전이 시도(STOP)');
        transBtn.type = 'button';
        transBtn.id = 'slot-adapter-transition-' + tool.id;
        transBtn.addEventListener('click', function () { runSlotTransition(tool.id); });
        td3.appendChild(gateBtn);
        td3.appendChild(document.createTextNode(' '));
        td3.appendChild(transBtn);
        tr.appendChild(td3);

        var td4 = document.createElement('td');
        td4.textContent = tool.manualFallback || '';
        tr.appendChild(td4);

        body.appendChild(tr);
      })(tools[i]);
    }
  }
  function runSlotGate(toolId) {
    slot.lastGateToolId = toolId;
    var state = slot.adapterStates[toolId] || 'UNCONNECTED';
    var res = SI.evaluateAdapterGate(toolId, state, {
      stop: true, approved: slot.approved, costKrw: 0, budgetLimitKrw: 0
    });
    var box = byId('slot-adapter-result');
    box.textContent = '[' + res.toolName + '] 상태 ' + res.state + ' (' + res.stateLabel + ') → ' +
      (res.allowed ? '허용' : '차단') + ' · 코드 ' + res.code +
      ' · 차단 사유: ' + (res.blockedBy.length ? res.blockedBy.join(', ') : '없음') +
      ' · 외부 호출 ' + res.externalCalls + '건 · 비용 ' + res.costKrw + '원' +
      ' · ' + res.reason + ' · 수동 대체: ' + res.manualFallback;
  }
  function runSlotTransition(toolId) {
    var toState = slot.adapterStates[toolId] || 'UNCONNECTED';
    var res = SI.transitionAdapterState(toolId, 'UNCONNECTED', toState, {
      stop: true, approved: slot.approved, costKrw: 0, budgetLimitKrw: 0
    });
    var box = byId('slot-adapter-result');
    box.textContent = '[전이 시도] ' + res.toolId + ' UNCONNECTED → ' + toState + ' · ' +
      (res.ok ? '허용' : '차단') + ' · 코드 ' + res.code +
      ' · STOP=TRUE 고정이므로 상태는 ' + res.state + '로 유지됩니다 · 외부 호출 ' + res.externalCalls + '건';
  }
  function initSlot() {
    if (!byId('integration-slot')) { return; }
    if (!SI) {
      slotErr('연동 슬롯 모듈(studio_integrations.js)을 불러오지 못했습니다.');
      return;
    }
    var reg = SI.createAdapterRegistry();
    slot.adapterStates = reg.states;
    slot.approved = false;
    resetSlotBundle();
    renderSlotAdapters();
    byId('slot-skill-apply').addEventListener('click', applySlotSkillCard);
    byId('slot-skill-default').addEventListener('click', function () {
      resetSlotBundle();
      byId('slot-skill-output').textContent = '기본 내장 샘플로 되돌렸습니다. 단계를 고르고 "이 단계에 스킬 카드 적용"을 누르세요.';
    });
    byId('slot-skill-import-btn').addEventListener('click', function () { byId('slot-skill-file').click(); });
    byId('slot-skill-file').addEventListener('change', function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (file) { importSlotSkillFile(file); }
      ev.target.value = '';
    });
    byId('slot-skill-export-md').addEventListener('click', function () {
      if (!guardExport('slot-skill-errors')) { return; }
      try {
        var md = SI.exportSkillCardBundleMd(slot.bundle);
        downloadBlob('studio-mvp-01-skill-cards-draft-' + tsStamp() + '.md', md, 'text/markdown;charset=utf-8');
        slotStatus('현재 번들 MD를 내보냈습니다. (' + SI.DRAFT_LABEL + ')');
      } catch (e) {
        slotErr(e && e.message ? e.message : String(e));
      }
    });
    byId('slot-adapter-approved').addEventListener('change', function (ev) {
      slot.approved = !!ev.target.checked;
      var badge = byId('slot-adapter-approval-badge');
      badge.textContent = slot.approved ? '로컬 모의 승인' : '미승인';
      badge.className = 'badge ' + (slot.approved ? 'warn' : 'off');
      if (slot.lastGateToolId) { runSlotGate(slot.lastGateToolId); }
    });
    byId('slot-adapter-reset').addEventListener('click', function () {
      for (var i = 0; i < SI.MOCK_TOOLS.length; i++) { slot.adapterStates[SI.MOCK_TOOLS[i].id] = 'UNCONNECTED'; }
      renderSlotAdapters();
      slot.lastGateToolId = '';
      byId('slot-adapter-result').textContent = '상태를 모두 UNCONNECTED로 되돌렸습니다.';
    });
  }

  // ------------------------------------------------------------------
  // 초기화 · 이벤트 배선
  // ------------------------------------------------------------------
  function init() {
    // 정적 입력 바인딩
    bindField('s1-topic', function () { return project.step1.topic; }, function (v) { project.step1.topic = v; }, 200);
    bindField('s1-user', function () { return project.step1.targetUser; }, function (v) { project.step1.targetUser = v; }, 200);
    bindField('s1-observation', function () { return project.step1.observation; }, function (v) { project.step1.observation = v; }, 4000);
    bindField('s2-who', function () { return project.step2.who; }, function (v) { project.step2.who = v; }, 200);
    bindField('s2-need', function () { return project.step2.need; }, function (v) { project.step2.need = v; }, 200);
    bindField('s2-insight', function () { return project.step2.insight; }, function (v) { project.step2.insight = v; }, 200);
    bindField('s2-statement', function () { return project.step2.statement; }, function (v) { project.step2.statement = v; }, 1000);
    bindField('s6c-title', function () { return project.step6.custom.title; }, function (v) { project.step6.custom.title = v; }, 200);
    bindField('s6c-intro', function () { return project.step6.custom.intro; }, function (v) { project.step6.custom.intro = v; }, 500);
    bindField('s6c-submit-label', function () { return project.step6.custom.submitLabel; }, function (v) { project.step6.custom.submitLabel = v; }, 60);
    bindField('s6c-success', function () { return project.step6.custom.successMessage; }, function (v) { project.step6.custom.successMessage = v; }, 500);

    // stepper / next / prev
    document.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t && t.getAttribute && t.getAttribute('data-next')) { tryNext(Number(t.getAttribute('data-next'))); }
      if (t && t.getAttribute && t.getAttribute('data-prev')) { goStep(Number(t.getAttribute('data-prev'))); }
    });
    document.addEventListener('click', rememberDelete, true);
    document.addEventListener('click', restoreDeleteFocus);
    byId('stepper').addEventListener('keydown', onStepperKeydown);

    // 1단계
    byId('s1-evidence-add').addEventListener('click', function () {
      var input = byId('s1-evidence-input');
      var v = clampText(input.value, 500).trim();
      if (!v) { err('s1-errors', '관찰 근거 내용을 입력해 주세요.'); input.focus(); return; }
      project.step1.evidence.push(v);
      input.value = '';
      err('s1-errors', '');
      renderStep1(); touch();
      input.focus();
    });
    byId('s1-evidence-input').addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') { ev.preventDefault(); byId('s1-evidence-add').click(); }
    });

    // 2단계: 한국어 주격 조사 — 받침이 있으면 '이', 없으면 '가' ( native: who가 → 재학생이 )
    function koreanSubjectParticle(word) {
      var s = String(word || '').replace(/\s+$/, '');
      if (!s) { return '가'; }
      var code = s.charCodeAt(s.length - 1);
      if (code >= 0xAC00 && code <= 0xD7A3) { return ((code - 0xAC00) % 28) ? '이' : '가'; }
      return '가';
    }
    byId('s2-build').addEventListener('click', function () {
      var who = clampText(byId('s2-who').value, 200).trim();
      var need = clampText(byId('s2-need').value, 200).trim();
      var insight = clampText(byId('s2-insight').value, 200).trim();
      if (!who || !need || !insight) { err('s2-errors', 'who / need / insight 세 칸을 모두 채워 주세요.'); return; }
      var stmt = 'How might we — ' + who + koreanSubjectParticle(who) + ' ' + need + ' 할 수 있도록, 우리는 ' + insight + ' 할 수 있을까?';
      project.step2.statement = clampText(stmt, 1000);
      byId('s2-statement').value = project.step2.statement;
      err('s2-errors', '');
      touch(); renderStepper();
      toast('HMW 문장을 만들었습니다. 필요하면 직접 고쳐 쓰세요.');
    });

    // 3단계
    byId('s3-criterion-add').addEventListener('click', function () {
      if (project.step3.criteria.length >= 8) { toast('평가 기준은 최대 8개까지입니다.'); return; }
      var idx = project.step3.criteria.length + 1;
      var nid = 'c' + idx;
      while (project.step3.criteria.some(function (c) { return c.id === nid; })) { idx++; nid = 'c' + idx; }
      project.step3.criteria.push({ id: nid, name: '새 기준 ' + idx, weight: 1 });
      invalidateIdeaResult(); renderStep3(); touch();
    });
    byId('s3-calc').addEventListener('click', calcIdeas);

    // 4단계
    byId('s4-similar-add').addEventListener('click', function () {
      project.step4.similar.push({ name: '', what: '', difference: '' });
      renderStep4(); touch();
    });
    byId('s4-obj-add').addEventListener('click', function () {
      project.step4.objections.push({ objection: '', response: '' });
      renderStep4(); touch();
    });

    // 5단계
    byId('s5-req-add').addEventListener('click', function () {
      project.step5.requirements.push({ text: '', acceptance: '' });
      renderStep5(); touch();
    });

    byId('s5-asg-add').addEventListener('click', function () {
      try { C.addAssignment(project); } catch (e) { err('s5-asg-errors', e.message || String(e)); return; }
      renderAssignments(); touch();
      byId('s5-asg-' + (project.step5.assignments.length - 1) + '-owner').focus();
    });

    // 6단계
    byId('s6c-field-add').addEventListener('click', function () {
      ui.customFields.push({ label: '', type: 'text', required: false, optionsText: '' });
      renderStep6(); touch();
    });
    byId('s6c-generate').addEventListener('click', generateCustomPrototype);
    byId('s6-download-html').addEventListener('click', exportArtifactHtml);
    byId('s6-download-md').addEventListener('click', exportArtifactMd);

    // 7단계
    byId('s7-defect-add').addEventListener('click', function () {
      ui.defects.push({ criterionId: '', severity: 'major', summary: '', hint: '' });
      renderStep7(); touch();
    });
    byId('s7-virtual-run').addEventListener('click', virtualRun);
    byId('s7-submit-review').addEventListener('click', submitReview);
    byId('s7-download-handoff').addEventListener('click', function () {
      if (!guardExport(null)) { return; }
      downloadBlob('studio-mvp-01-handoff-' + tsStamp() + '.md', buildHandoffMd(), 'text/markdown;charset=utf-8');
      toast('독립 검토 인계서(MD)를 내보냈습니다.');
    });

    // 8단계
    byId('s8-apply-fix').addEventListener('click', applyFixAction);
    byId('s8-auto-run').addEventListener('click', autoRunExample);
    byId('s8-approve').addEventListener('click', function () { decideApproval(true); });
    byId('s8-reject').addEventListener('click', function () { decideApproval(false); });
    byId('s8-download-final').addEventListener('click', downloadFinal);

    // 9단계
    byId('s9-download-summary-md').addEventListener('click', exportSummaryMd);
    byId('s9-download-summary-html').addEventListener('click', exportSummaryHtml);
    byId('s9-download-source-md').addEventListener('click', exportSourceMd);
    byId('s9-download-record-json').addEventListener('click', exportJson);

    // 헤더
    byId('btn-new').addEventListener('click', newProject);
    byId('btn-example-p1').addEventListener('click', function () { loadExample('problem-01-campus-facility-report'); });
    byId('btn-example-p2').addEventListener('click', function () { loadExample('problem-02-team-schedule'); });
    byId('btn-example-p3').addEventListener('click', function () { loadExample('problem-03-small-business-promo'); });
    byId('btn-export-json').addEventListener('click', exportJson);
    byId('btn-import').addEventListener('click', function () { byId('file-import').click(); });
    byId('file-import').addEventListener('change', function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (file) { importFile(file); }
      ev.target.value = '';
    });
    byId('btn-stop').addEventListener('click', toggleStop);

    // 초기 상태
    var raw = null;
    try { raw = window.localStorage.getItem(STORAGE_KEY); } catch (e) { raw = null; }
    var initNotice = '';
    if (raw) {
      try {
        project = C.normalizeProject(JSON.parse(raw));
        if (project.step8 && project.step8.loop && project.step8.loop.recheckRequired) {
          initNotice = '저장된 초안의 승인 상태는 신뢰하지 않아 승인 대기로 되돌렸습니다 — 8단계에서 승인자 이름을 다시 적어 승인 게이트를 재확인하세요.';
        }
        initNotice = [initNotice, assignmentRecheckNotice()].filter(Boolean).join(' / ');
        ui.customFields = ((project.step6.custom && project.step6.custom.fields) || []).map(function (f) {
          return { label: f.label || '', type: f.type || 'text', required: !!f.required, optionsText: (f.options || []).join(', ') };
        });
        toast('저장된 초안을 불러왔습니다.');
      } catch (e) {
        project = C.createEmptyProject();
        setBanner('저장된 초안을 읽을 수 없어 새 프로젝트로 시작했습니다. (' + (e && e.message ? e.message : '') + ')', 'error');
      }
    } else {
      project = C.createEmptyProject();
    }
    if (readStopLatch()) {
      project.stop = true;
      var latchedLoop = project.step8 && project.step8.loop;
      if (latchedLoop && latchedLoop.status === C.STATUS.RUNNING) { C.haltByStop(latchedLoop, 'stop_manual'); }
      setBanner('STOP이 켜져 있어 입력·편집·저장·내보내기가 잠겨 있습니다. 상단 "STOP 해제(사용자 확인)"을 누르면 다시 편집·저장됩니다.', 'error');
    } else if (initNotice) {
      setBanner(initNotice, 'info');
    }
    ui.customFields = ui.customFields.length ? ui.customFields : [{ label: '', type: 'text', required: true, optionsText: '' }];
    try {
      syncFields();
      setStep(1);
      renderAll();
    } catch (e) {
      // 마지막 안전망: 초기 렌더가 실패해도 페이지를 죽이지 않고 빈 프로젝트로 복구한다.
      project = C.createEmptyProject();
      ui.customFields = [{ label: '', type: 'text', required: true, optionsText: '' }];
      syncFields();
      try { renderAll(); } catch (e2) { /* noop */ }
      setBanner('초기 화면을 그리지 못해 빈 프로젝트로 시작했습니다. (' + (e && e.message ? e.message : '') + ')', 'error');
    }
    initSlot();
    // STOP 래치로 복원된 경우 initSlot()이 동적으로 만든 연동 슬롯 버튼까지 다시 잠근다.
    applyStopLock();
  }

  window.StudioApp = {
    getProject: function () { return project; },
    storageKey: STORAGE_KEY
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
