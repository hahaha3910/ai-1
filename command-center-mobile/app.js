/*
 * Research Lab Command Center — mobile offline PoC.
 *
 * Hard constraints implemented here:
 * - Offline only: no network calls (CSP connect-src 'none'; no fetch/XHR/socket code).
 * - Read-first status from a local snapshot text; 5-minute timer re-parses that text.
 * - DOM is built with createElement + textContent only (no HTML string sinks).
 * - Snapshot objects are rebuilt with explicit whitelists into null-prototype objects.
 * - Sensitive token patterns block import, are masked in findings, and are redacted
 *   from every rendered field.
 * - Command generator only prepares one-line JSON / TSV for manual copy. It never
 *   sends or writes anything to the sheet.
 */
(function () {
  'use strict';

  var REFRESH_INTERVAL_MS = 5 * 60 * 1000;
  var MAX_SNAPSHOT_CHARS = 500000;
  var MAX_SNAPSHOT_BYTES = 1500000;
  var DEFAULT_STALE_HOURS = 72;
  var MAX_STALE_HOURS = 24 * 365;
  var HOUR_MS = 60 * 60 * 1000;
  var MAX_SUMMARY_ITEMS = 12;
  var MESSAGE_LIMIT = 8;
  var SNAPSHOT_SCHEMA = 'command-center-mobile.snapshot.v1';
  var MAX_ITEMS = { tracks: 20, agents: 30, tasks: 200, messages: 200 };

  var STATE_LABELS = { waiting: '대기', working: '진행', blocked: '막힘', unknown: '미확인' };
  var STATE_TONES = { waiting: 'tone-warn', working: 'tone-ok', blocked: 'tone-danger', unknown: 'tone-neutral' };
  var IDENTITY_LABELS = {
    registered: '',
    unlisted: '',
    ambiguous: '별칭 미해결',
    unregistered: '미등록 이름'
  };
  var CONFLICT_LABELS = { status: '상태', owner: '담당', content: '내용' };
  var TONES = { ok: true, warn: true, danger: true, neutral: true };

  // Each pattern: kind, label, source, flags (default 'g'), optional requires (fast-exit char),
  // optional compactSource (whitespace-stripped second pass for strong secret prefixes),
  // optional allowIdentifier (long-token exemptions: git SHA-1/SHA-256, UUID, own msg_id/dedup_key).
  var SENSITIVE_PATTERNS = [
    {
      kind: 'api-key',
      label: 'API 키 의심',
      source: '(?:AIza[0-9A-Za-z_\\-]{16,}|\\bAKIA[0-9A-Z]{16}|(?<![A-Za-z0-9_\\-])sk-[A-Za-z0-9_\\-]{16,})',
      flags: 'g',
      compactSource: '(?:AIza[0-9A-Za-z_\\-]{16,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_\\-]{16,})',
      compactFlags: 'g'
    },
    {
      kind: 'github-token',
      label: 'GitHub 토큰 의심',
      source: '(?:ghp|gho|ghu|ghs|ghr|github_pat)_[0-9A-Za-z_]{16,}',
      flags: 'g',
      compactSource: '(?:ghp|gho|ghu|ghs|ghr|github_pat)_[0-9A-Za-z_]{16,}',
      compactFlags: 'g'
    },
    {
      kind: 'private-key',
      label: '개인키 블록 의심',
      source: '-----BEGIN (?:PGP PRIVATE KEY BLOCK|[A-Z ]*PRIVATE KEY)-----',
      flags: 'gi',
      compactSource: '-----BEGIN(?:PGP[A-Z]*PRIVATEKEY(?:BLOCK)?|[A-Z]*PRIVATEKEY)-----',
      compactFlags: 'gi'
    },
    {
      kind: 'bearer',
      label: 'Bearer 토큰 의심',
      source: 'Bearer[ \\t]+[A-Za-z0-9._\\-]{16,}',
      flags: 'gi',
      compactSource: 'Bearer(?=[A-Za-z0-9._\\-]*[0-9])[A-Za-z0-9._\\-]{16,}',
      compactFlags: 'gi'
    },
    {
      kind: 'slack-token',
      label: 'Slack 토큰 의심',
      source: 'xox[baprs]-[0-9A-Za-z\\-]{10,}',
      flags: 'g',
      compactSource: 'xox[baprs]-[0-9A-Za-z\\-]{10,}',
      compactFlags: 'g'
    },
    {
      kind: 'email',
      label: '이메일 의심',
      // Bounded local/domain quantifiers avoid O(n^2) backtracking; requires '@' fast-exit.
      source: '[A-Za-z0-9._%+\\-]{1,64}@[A-Za-z0-9.\\-]{1,255}\\.[A-Za-z]{2,24}',
      flags: 'g',
      requires: '@'
    },
    {
      kind: 'phone-kr',
      label: '전화번호 의심',
      source: '(?:\\+82[\\-\\s.]?0?1[016789][\\-\\s.]?\\d{3,4}[\\-\\s.]?\\d{4}|\\+82[\\-\\s.]?0?2[\\-\\s.]?\\d{3,4}[\\-\\s.]?\\d{4}|\\b01[016789][\\-\\s.]?\\d{3,4}[\\-\\s.]?\\d{4}|\\b02[\\-\\s.]?\\d{3,4}[\\-\\s.]?\\d{4})\\b',
      flags: 'g'
    },
    {
      kind: 'long-token',
      label: '긴 무작위 토큰 의심',
      source: '\\b(?=[A-Za-z0-9_\\-]{32,}\\b)(?=[A-Za-z0-9_\\-]*[0-9])[A-Za-z0-9_\\-]{32,}\\b',
      flags: 'g',
      allowIdentifier: true
    }
  ];

  // Structurally public identifiers and this app's own generated ids are not secrets.
  // Known secret prefixes (sk-, ghp_, AIza, AKIA, xox*, Bearer ...) never match these.
  var ALLOWED_IDENTIFIER_PATTERNS = [
    /^[0-9a-fA-F]{40}$/,
    /^[0-9a-fA-F]{64}$/,
    /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/,
    /^USER-MSG-[0-9]{8}-[0-9]{4}-(?:STATUS_CHECK|PAUSE_ALL|APPROVE_MERGE|ASSIGN_TASK|CUSTOM)(?:-[0-9]+)?$/,
    /^user-msg-[0-9]{8}-[0-9]{4}-(?:status_check|pause_all|approve_merge|assign_task|custom)(?:-[0-9]+)?$/
  ];

  // Invisible format / bidi / filler characters stripped before scanning (PKL3 T-34, PKL2 P3-06,
  // T-42 / O-06): the explicit 27 code points — soft hyphen, CGJ, ALM, Mongolian vowel separator,
  // zero-width + LRM/RLM (200B-200F), bidi embedding/override/isolate + invisible operators
  // (202A-202E, 2060-2069), BOM/ZWNBSP, Hangul filler, Braille blank — plus every Unicode
  // Format character (\p{Cf}, ES2018 `u` flag; QuickJS 1.19.4 and Chromium both support it) and
  // the 9 Cf code points newer than QuickJS's Unicode tables (U+0890-0891, U+13439-1343F) listed
  // explicitly so both engines strip the same set.
  var INVISIBLE_CHAR_RE = /[\u00AD\u034F\u061C\u180E\u200B-\u200F\u202A-\u202E\u2060-\u2069\u3164\u2800\uFEFF\u0890-\u0891\u{13439}-\u{1343F}\p{Cf}]/gu;
  var FULLWIDTH_CHAR_RE = /[\uFF01-\uFF5E]/g;
  var CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/g;
  // Per-(stamp|type) counters so same-minute A -> B -> A still gets -2 for the second A (C-13c).
  var commandSequence = Object.create(null);

  var COMMAND_TYPES = {
    STATUS_CHECK: { label: 'STATUS_CHECK — 현황 확인', detailOptional: true, detailLabel: '추가 확인 사항 (선택)', needsAssignee: false, needsMergeRef: false },
    PAUSE_ALL: { label: 'PAUSE_ALL — 전체 일시정지', detailOptional: true, detailLabel: '사유 (선택)', needsAssignee: false, needsMergeRef: false },
    APPROVE_MERGE: { label: 'APPROVE_MERGE — 병합 승인', detailOptional: true, detailLabel: '승인 범위·메모 (선택)', needsAssignee: false, needsMergeRef: true },
    ASSIGN_TASK: { label: 'ASSIGN_TASK — 과제 배정', detailOptional: false, detailLabel: '과제 내용 (필수)', needsAssignee: true, needsMergeRef: false },
    CUSTOM: { label: 'CUSTOM — 자유 한 줄 명령', detailOptional: false, detailLabel: '한 줄 명령 (필수)', needsAssignee: false, needsMergeRef: false }
  };

  var state = {
    rawText: null,
    snapshot: null,
    loadedAt: null,
    lastRefreshAt: null,
    nextRefreshAt: null,
    refreshCount: 0,
    refreshTimer: null,
    tickTimer: null,
    pendingCommand: null,
    confirmedCommand: null,
    targetSignature: ''
  };

  /* ---------- DOM helpers (textContent only) ---------- */

  function byId(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node && node.firstChild) node.removeChild(node.firstChild);
  }

  function setText(node, text) {
    if (node) node.textContent = text === undefined || text === null ? '' : String(text);
  }

  function addPill(container, text, toneClass) {
    container.appendChild(el('span', 'pill ' + toneClass, text));
  }

  function addMetaRow(dl, term, value) {
    dl.appendChild(el('dt', null, term));
    dl.appendChild(el('dd', null, value === undefined || value === null || value === '' ? '-' : value));
  }

  function announce(text) {
    setText(byId('refreshAnnounce'), text);
  }

  /* ---------- Safe object helpers ---------- */

  function hasOwn(obj, key) {
    return Object.prototype.hasOwnProperty.call(obj, key);
  }

  function getOwn(obj, key, fallback) {
    if (obj === null || typeof obj !== 'object') return fallback;
    if (!hasOwn(obj, key)) return fallback;
    return obj[key];
  }

  function isRecord(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  }

  function ownBool(obj, key) {
    var v = getOwn(obj, key, null);
    if (v === true) return true;
    if (v === false) return false;
    return null;
  }

  function ownNumber(obj, key) {
    var v = getOwn(obj, key, null);
    if (typeof v === 'number' && isFinite(v)) return v;
    return null;
  }

  /* ---------- Sensitive token guard ---------- */

  function maskPreview(value) {
    var s = String(value === undefined || value === null ? '' : value);
    if (s.length <= 4) return '••••';
    return s.slice(0, 4) + '••••••';
  }

  function normalizeForScan(text) {
    var s = String(text === undefined || text === null ? '' : text);
    s = s.replace(INVISIBLE_CHAR_RE, '');
    s = s.replace(FULLWIDTH_CHAR_RE, function (ch) {
      return String.fromCharCode(ch.charCodeAt(0) - 0xFEE0);
    });
    return s.replace(/\u3000/g, ' ');
  }

  function isAllowedIdentifier(token) {
    for (var i = 0; i < ALLOWED_IDENTIFIER_PATTERNS.length; i++) {
      if (ALLOWED_IDENTIFIER_PATTERNS[i].test(token)) return true;
    }
    return false;
  }

  // Whitespace-stripped scan text plus a compact-index -> original-index map.
  // origins is null when the text has no whitespace (the compact pass is then not needed).
  function buildCompactScan(text) {
    if (!/\s/.test(text)) return { text: text, origins: null, source: text };
    var chars = [];
    var origins = [];
    var wsRe = /\s+/g;
    var last = 0;
    var m;
    while ((m = wsRe.exec(text)) !== null) {
      if (m[0].length === 0) { wsRe.lastIndex += 1; continue; }
      for (var i = last; i < m.index; i++) { chars.push(text.charAt(i)); origins.push(i); }
      last = m.index + m[0].length;
    }
    for (var j = last; j < text.length; j++) { chars.push(text.charAt(j)); origins.push(j); }
    return { text: chars.join(''), origins: origins, source: text };
  }

  // The compact pass drops spaces, so a normal word ending in "sk-" ("disk- usage ...",
  // "task- 20261222...", "mask- ...") collapses into an sk- API key look-alike. The raw
  // source already has (?<![A-Za-z0-9_\-]) in front of sk-; enforce the same left token
  // boundary in original-text coordinates for compact-only sk- matches (PKL3 T-36 / PKL2 P3-05).
  function isCompactTokenBoundary(p, m, compactMap) {
    if (!compactMap || !compactMap.origins) return true;
    if (p.kind !== 'api-key' || m[0].slice(0, 3) !== 'sk-') return true;
    return isCompactLeftBoundaryOk(m.index, compactMap);
  }

  // ASCII [A-Za-z0-9_-] check by char code (same set as the raw (?<![A-Za-z0-9_\-]) boundary).
  function isCompactWordChar(code) {
    return (code >= 48 && code <= 57) || (code >= 65 && code <= 90) || (code >= 97 && code <= 122) ||
      code === 95 || code === 45;
  }

  function isCompactLeftBoundaryOk(compactIndex, compactMap) {
    var origin = compactMap.origins[compactIndex];
    if (origin === undefined || origin <= 0) return true;
    return !isCompactWordChar(compactMap.source.charCodeAt(origin - 1));
  }

  // A rejected compact sk- match must not swallow the rest of its span (PKL3 T-43 / PKL2 P3-07):
  // "disk- sk- <token>" compacts to "disk-sk-<token>" and the greedy regex first matches
  // "sk-sk-<token>" starting inside "disk-"; that match fails the left boundary check, and
  // leaving lastIndex at its end hides the real "sk-<token>" nested inside it (same for
  // "disk- AIza ...", "disk- AKIA ...", "disk-\nsk- ..."). Resume at the next position that can
  // start an accepted api-key match: nested "sk-" candidates failing the same boundary are
  // skipped in O(1) before the regex runs, so a rejected span is scanned at most once
  // (500k "disk- " stays linear) and the resume index is always at least m.index + 1.
  function compactResumeIndex(text, m, compactMap) {
    var limit = m.index + m[0].length;
    var base = m.index + 1;
    // Search only inside the rejected span so an absent prefix never rescans the whole text.
    var span = text.slice(base, limit);
    var iSk = span.indexOf('sk-');
    var iAz = span.indexOf('AIza');
    var iAk = span.indexOf('AKIA');
    while (true) {
      var next = -1;
      if (iSk >= 0) next = iSk;
      if (iAz >= 0 && (next < 0 || iAz < next)) next = iAz;
      if (iAk >= 0 && (next < 0 || iAk < next)) next = iAk;
      if (next < 0) return limit;
      var isSk = span.charCodeAt(next) === 115 && span.charCodeAt(next + 1) === 107 && span.charCodeAt(next + 2) === 45;
      if (!isSk || isCompactLeftBoundaryOk(base + next, compactMap)) return base + next;
      iSk = span.indexOf('sk-', next + 1);
    }
  }

  function collectSensitiveMatches(findings, seen, text, compact, compactMap) {
    for (var i = 0; i < SENSITIVE_PATTERNS.length; i++) {
      var p = SENSITIVE_PATTERNS[i];
      var source = compact ? p.compactSource : p.source;
      if (!source) continue;
      if (!compact && p.requires && text.indexOf(p.requires) < 0) continue;
      var re = new RegExp(source, compact ? (p.compactFlags || p.flags || 'g') : (p.flags || 'g'));
      var m;
      while ((m = re.exec(text)) !== null) {
        if (m[0] === '') { re.lastIndex += 1; continue; }
        if (compact && !isCompactTokenBoundary(p, m, compactMap)) {
          // T-43 / P3-07: do not consume a rejected match; re-scan from m.index + 1 or later.
          re.lastIndex = compactResumeIndex(text, m, compactMap);
          continue;
        }
        if (p.allowIdentifier && isAllowedIdentifier(m[0])) continue;
        var preview = maskPreview(m[0]);
        var key = p.kind + '|' + preview;
        if (!hasOwn(seen, key)) {
          seen[key] = true;
          findings.push({ kind: p.kind, label: p.label, preview: preview });
          if (findings.length >= 20) return findings;
        }
      }
    }
    return findings;
  }

  function scanSensitiveText(text) {
    var findings = [];
    var seen = Object.create(null);
    var src = String(text === undefined || text === null ? '' : text);
    collectSensitiveMatches(findings, seen, src, false, null);
    if (findings.length >= 20) return findings;
    // Second pass on invisible-char-stripped / full-width-folded text (ZWSP split, 전각 digits).
    var normalized = normalizeForScan(src);
    if (normalized !== src) {
      collectSensitiveMatches(findings, seen, normalized, false, null);
      if (findings.length >= 20) return findings;
    }
    // Third pass on whitespace-stripped text, strong secret prefixes only (token split by space).
    var compactScan = buildCompactScan(normalized);
    if (compactScan.text !== normalized) {
      collectSensitiveMatches(findings, seen, compactScan.text, true, compactScan);
    }
    return findings;
  }

  function redactSensitive(value) {
    var out = normalizeForScan(value);
    for (var i = 0; i < SENSITIVE_PATTERNS.length; i++) {
      var p = SENSITIVE_PATTERNS[i];
      if (p.requires && out.indexOf(p.requires) < 0) continue;
      out = out.replace(new RegExp(p.source, p.flags || 'g'), function (match) {
        if (p.allowIdentifier && isAllowedIdentifier(match)) return match;
        return '[차단:' + p.kind + ']';
      });
    }
    var compactScan = buildCompactScan(out);
    if (compactScan.text !== out) {
      var compactFindings = [];
      var compactSeen = Object.create(null);
      collectSensitiveMatches(compactFindings, compactSeen, compactScan.text, true, compactScan);
      if (compactFindings.length > 0) return '[차단:' + compactFindings[0].kind + ']';
    }
    return out;
  }

  /* ---------- Snapshot sanitizing (whitelist -> null-prototype) ---------- */

  // Masking only the header would leave the key body readable, so drop the whole block.
  function dropPrivateKeyBlocks(s) {
    var norm = normalizeForScan(s);
    if (norm.indexOf('-----') < 0) return s;
    return norm
      .replace(/-----BEGIN (?:PGP PRIVATE KEY BLOCK|[A-Za-z ]*PRIVATE KEY)-----[\s\S]*?(?:-----END (?:PGP PRIVATE KEY BLOCK|[A-Za-z ]*PRIVATE KEY)-----|$)/gi, '[개인키 가림]')
      .replace(/^[\s\S]*-----END (?:PGP PRIVATE KEY BLOCK|[A-Za-z ]*PRIVATE KEY)-----/i, '[개인키 가림]');
  }

  function cleanText(value, maxLen) {
    if (typeof value !== 'string' && typeof value !== 'number') return '';
    var s = String(value).replace(CONTROL_CHAR_RE, ' ');
    s = redactSensitive(dropPrivateKeyBlocks(s)).replace(/\s+/g, ' ').trim();
    return s.slice(0, maxLen || 500);
  }

  function cleanId(value) {
    return cleanText(value, 80);
  }

  function cleanTone(value) {
    var s = cleanText(value, 16);
    return hasOwn(TONES, s) ? s : 'neutral';
  }

  function cleanState(value) {
    var s = cleanText(value, 16).toLowerCase();
    if (hasOwn(STATE_LABELS, s)) return s;
    return 'unknown';
  }

  function sliceItems(value, limit) {
    return Array.isArray(value) ? value.slice(0, limit) : [];
  }

  function cleanCount(value, fallback) {
    return typeof value === 'number' && isFinite(value) && value >= 0 ? Math.floor(value) : fallback;
  }

  function cleanList(value, limit, maxLen) {
    return sliceItems(value, limit).map(function (v) { return cleanText(v, maxLen); }).filter(Boolean);
  }

  function cleanStaleHours(value) {
    return typeof value === 'number' && isFinite(value) && value > 0 && value <= MAX_STALE_HOURS
      ? value : DEFAULT_STALE_HOURS;
  }

  // Future timestamps (relative to the snapshot) and unreadable ones are never
  // treated as "latest": they sort last and carry no age.
  function usableTime(value, refMs) {
    var t = parseTime(value);
    return !isNaN(t) && !isNaN(refMs) && t > refMs ? NaN : t;
  }

  function sortNewestFirst(items, timeKey, refMs) {
    items.sort(function (a, b) {
      var av = usableTime(a[timeKey], refMs);
      var bv = usableTime(b[timeKey], refMs);
      if (isNaN(av) && isNaN(bv)) return 0;
      if (isNaN(av)) return 1;
      if (isNaN(bv)) return -1;
      if (bv === av) return 0;
      return bv > av ? 1 : -1;
    });
    return items;
  }

  function sanitizeSnapshot(raw) {
    var snap = Object.create(null);
    snap.schema = SNAPSHOT_SCHEMA;
    snap.synthetic = getOwn(raw, 'synthetic', false) === true;
    snap.generated_at = cleanText(getOwn(raw, 'generated_at', ''), 40);
    snap.stale_hours = cleanStaleHours(getOwn(raw, 'staleThresholdHours', null));
    var refMs = refTimeMs(snap);

    var rawGates = getOwn(raw, 'gates', null);
    if (isRecord(rawGates)) {
      var gates = Object.create(null);
      gates.stop = ownBool(rawGates, 'stop');
      gates.main_unchanged = ownBool(rawGates, 'main_unchanged');
      gates.origin_main = cleanText(getOwn(rawGates, 'origin_main', ''), 16);
      gates.cost_krw = ownNumber(rawGates, 'cost_krw');
      gates.note = cleanText(getOwn(rawGates, 'note', ''), 160);
      snap.gates = gates;
    } else {
      snap.gates = null;
    }

    var tracks = [];
    sliceItems(getOwn(raw, 'tracks', null), MAX_ITEMS.tracks).forEach(function (r) {
      if (!isRecord(r)) return;
      var t = Object.create(null);
      t.id = cleanId(getOwn(r, 'id', ''));
      t.name = cleanText(getOwn(r, 'name', ''), 80);
      t.branch = cleanText(getOwn(r, 'branch', ''), 80);
      t.commit = cleanText(getOwn(r, 'commit', ''), 16);
      t.status = cleanText(getOwn(r, 'status', ''), 120);
      t.tone = cleanTone(getOwn(r, 'status_tone', ''));
      t.gate = cleanText(getOwn(r, 'gate', ''), 120);
      t.owner = cleanId(getOwn(r, 'owner', ''));
      t.updated_at = cleanText(getOwn(r, 'updated_at', ''), 40);
      t.note = cleanText(getOwn(r, 'note', ''), 200);
      tracks.push(t);
    });
    snap.tracks = tracks;

    var agents = [];
    sliceItems(getOwn(raw, 'agents', null), MAX_ITEMS.agents).forEach(function (r) {
      if (!isRecord(r)) return;
      var a = Object.create(null);
      a.id = cleanId(getOwn(r, 'id', ''));
      a.name = cleanText(getOwn(r, 'name', ''), 80);
      a.role = cleanText(getOwn(r, 'role', ''), 100);
      a.state = cleanState(getOwn(r, 'state', ''));
      // Older snapshots mixed assignment and connection timestamps in last_active_at.
      // Never interpret that legacy field as sender evidence.
      a.last_sent_at = cleanText(getOwn(r, 'last_sent_at', ''), 40);
      a.last_verified_at = cleanText(getOwn(r, 'last_verified_at', ''), 40);
      var registered = getOwn(r, 'connection_registered', null);
      a.connection_registered = typeof registered === 'boolean' ? registered : null;
      a.note = cleanText(getOwn(r, 'note', ''), 160);
      a.last_sent_date_only = getOwn(r, 'last_sent_date_only', false) === true;
      var identity = cleanText(getOwn(r, 'identity_status', ''), 16);
      a.identity = hasOwn(IDENTITY_LABELS, identity) ? identity : 'unlisted';
      a.candidates = cleanList(getOwn(r, 'identity_candidates', null), 5, 80);
      a.registry_rows = cleanCount(getOwn(r, 'registry_rows', 0), 0);
      a.other_count = cleanCount(getOwn(r, 'other_status_count', 0), 0);
      a.open_task_count = cleanCount(getOwn(r, 'open_task_count', null), null);
      var rawCounts = getOwn(r, 'task_counts', null);
      a.counts = null;
      if (isRecord(rawCounts)) {
        a.counts = Object.create(null);
        ['OPEN', 'IN_PROGRESS', 'BLOCKED', 'DONE'].forEach(function (k) {
          a.counts[k] = cleanCount(getOwn(rawCounts, k, 0), 0);
        });
      }
      a.current = [];
      sliceItems(getOwn(r, 'current_tasks', null), 3).forEach(function (c) {
        if (!isRecord(c)) return;
        var item = Object.create(null);
        item.id = cleanId(getOwn(c, 'id', ''));
        item.title = cleanText(getOwn(c, 'title', ''), 160);
        item.status = cleanText(getOwn(c, 'status', ''), 24);
        a.current.push(item);
      });
      agents.push(a);
    });
    snap.agents = agents;

    // Sort newest-first BEFORE the MAX_ITEMS cap so an oldest-first input never
    // drops the latest tasks/messages (PKL3 D-16/D-17).
    var tasks = [];
    var rawTasks = getOwn(raw, 'tasks', null);
    if (Array.isArray(rawTasks)) {
      for (var ti = 0; ti < rawTasks.length; ti++) {
        var tr = rawTasks[ti];
        if (!isRecord(tr)) continue;
        var t = Object.create(null);
        t.id = cleanId(getOwn(tr, 'id', ''));
        t.title = cleanText(getOwn(tr, 'title', ''), 160);
        t.owner = cleanId(getOwn(tr, 'owner', ''));
        t.status = cleanText(getOwn(tr, 'status', ''), 24);
        t.updated_at = cleanText(getOwn(tr, 'updated_at', ''), 40);
        t.owner_raw = cleanId(getOwn(tr, 'owner_raw', ''));
        t.duplicate_count = cleanCount(getOwn(tr, 'duplicate_count', 1), 1);
        t.conflict_fields = cleanList(getOwn(tr, 'conflict_fields', null), 3, 16)
          .filter(function (f) { return hasOwn(CONFLICT_LABELS, f); });
        tasks.push(t);
      }
    }
    markDuplicateTasks(tasks);
    snap.tasks = sortNewestFirst(tasks, 'updated_at', refMs).slice(0, MAX_ITEMS.tasks);

    var messages = [];
    var rawMessages = getOwn(raw, 'messages', null);
    if (Array.isArray(rawMessages)) {
      for (var mi = 0; mi < rawMessages.length; mi++) {
        var mr = rawMessages[mi];
        if (!isRecord(mr)) continue;
        var m = Object.create(null);
        m.id = cleanId(getOwn(mr, 'id', ''));
        m.time = cleanText(getOwn(mr, 'time', ''), 40);
        m.sender = cleanId(getOwn(mr, 'sender', ''));
        m.sender_raw = cleanId(getOwn(mr, 'sender_raw', ''));
        m.subject = cleanText(getOwn(mr, 'subject', ''), 160);
        m.text = cleanText(getOwn(mr, 'text', ''), 400);
        messages.push(m);
      }
    }
    // Taken before the display cap, so a chatty AI cannot push another one's last send out.
    snap.latest_sent = Object.create(null);
    messages.forEach(function (m) {
      var ms = usableTime(m.time, refMs);
      var key = 'id:' + m.sender;
      if (m.sender && !isNaN(ms) && !(snap.latest_sent[key] >= ms)) snap.latest_sent[key] = ms;
    });
    snap.messages = sortNewestFirst(messages, 'time', refMs).slice(0, MAX_ITEMS.messages);

    function mapSummary(key, fields, source) {
      var out = [];
      sliceItems(getOwn(source || raw, key, null), MAX_SUMMARY_ITEMS).forEach(function (r) {
        if (!isRecord(r)) return;
        var item = Object.create(null);
        fields.forEach(function (f) { item[f] = cleanText(getOwn(r, f, ''), 200); });
        item.words = cleanList(getOwn(r, 'verdict_words', null), 5, 16);
        item.cost = cleanCount(getOwn(r, 'cost_krw', null), null);
        item.rows = cleanCount(getOwn(r, 'rows', null), null);
        item.statuses = cleanList(getOwn(r, 'statuses', null), 6, 24);
        item.candidates = cleanList(getOwn(r, 'candidates', null), 5, 80);
        item.fields = cleanList(getOwn(r, 'conflict_fields', null), 3, 16)
          .filter(function (f) { return hasOwn(CONFLICT_LABELS, f); });
        item.withdrawn = getOwn(r, 'withdrawn_by_requester', false) === true;
        out.push(item);
      });
      return out;
    }
    snap.reports = mapSummary('reports', ['id', 'time', 'author', 'title']);
    snap.outputs = mapSummary('outputs', ['task_id', 'owner', 'status', 'ref', 'time']);
    snap.approvals = mapSummary('approvals', ['id', 'source', 'requester', 'text', 'time']);
    snap.duplicates = mapSummary('duplicate_tasks', ['id']);
    var agg = getOwn(raw, 'aggregates', null);
    var ident = isRecord(agg) ? getOwn(agg, 'identity', null) : null;
    snap.unresolved = mapSummary('unresolved', ['name'], isRecord(ident) ? ident : Object.create(null));
    snap.totals = readTotals(getOwn(raw, 'aggregates', null));

    return snap;
  }

  // Rows that share a task id are never merged or dropped, only labelled. Snapshots
  // written before duplicate_count existed are checked here as well.
  function markDuplicateTasks(tasks) {
    var groups = Object.create(null);
    tasks.forEach(function (t) {
      if (!t.id) return;
      var key = 'id:' + t.id;
      if (!groups[key]) groups[key] = [];
      groups[key].push(t);
    });
    Object.keys(groups).forEach(function (key) {
      var group = groups[key];
      if (group.length < 2) return;
      [['status', 'status'], ['owner', 'owner'], ['content', 'title']].forEach(function (pair) {
        var differs = group.some(function (t) { return t[pair[1]] !== group[0][pair[1]]; });
        if (!differs) return;
        group.forEach(function (t) {
          if (t.conflict_fields.indexOf(pair[0]) < 0) t.conflict_fields.push(pair[0]);
        });
      });
      group.forEach(function (t) { t.duplicate_count = Math.max(t.duplicate_count, group.length); });
    });
  }

  // Full-sheet counts from the exporter. Missing values stay null so the screen can
  // say "미확인" instead of showing a reassuring zero.
  function readTotals(aggregates) {
    var src = isRecord(aggregates) ? aggregates : {};
    function section(name) {
      var v = getOwn(src, name, null);
      return isRecord(v) ? v : {};
    }
    function num(rec, key) { return cleanCount(getOwn(rec, key, null), null); }
    var totals = Object.create(null);
    var tasks = section('tasks');
    var status = getOwn(tasks, 'byStatus', null);
    status = isRecord(status) ? status : {};
    totals.rows = num(tasks, 'total');
    totals.unique = num(tasks, 'uniqueIds');
    totals.stale = num(tasks, 'stale');
    totals.duplicate_ids = num(tasks, 'duplicateIds');
    totals.status_conflicts = num(tasks, 'statusConflicts');
    totals.open = num(status, 'OPEN');
    totals.in_progress = num(status, 'IN_PROGRESS');
    totals.blocked = num(status, 'BLOCKED');
    totals.done = num(status, 'DONE');
    totals.other = num(status, 'OTHER');
    totals.future_tasks = num(tasks, 'futureTime');
    totals.future_messages = num(section('messages'), 'futureTime');
    totals.approvals = num(section('approvals'), 'total');
    totals.unresolved = num(section('identity'), 'unresolvedCount');
    totals.omitted_agents = num(section('identity'), 'omittedAgents');
    totals.cost_total = num(section('costs'), 'recordedTotalKrw');
    totals.cost_rows = num(section('costs'), 'reportRows');
    totals.cost_unknown = num(section('costs'), 'unknownRows');
    return totals;
  }

  function parseSnapshotText(text) {
    if (typeof text !== 'string') {
      return { ok: false, blocked: false, error: '스냅샷 텍스트가 비어 있습니다.' };
    }
    var trimmed = text.trim();
    if (!trimmed) {
      return { ok: false, blocked: false, error: 'JSON을 붙여넣거나 파일을 선택하세요.' };
    }
    if (text.length > MAX_SNAPSHOT_CHARS) {
      return { ok: false, blocked: false, error: '스냅샷이 너무 큽니다 (최대 ' + MAX_SNAPSHOT_CHARS + '자).' };
    }
    var findings = scanSensitiveText(text);
    if (findings.length > 0) {
      return {
        ok: false,
        blocked: true,
        error: '민감정보 의심 패턴 ' + findings.length + '건이 감지되어 불러오기를 차단했습니다.',
        findings: findings
      };
    }
    var raw;
    try {
      raw = JSON.parse(trimmed);
    } catch (err) {
      return { ok: false, blocked: false, error: 'JSON 형식 오류입니다. 쉼표와 따옴표를 확인하세요.' };
    }
    if (!isRecord(raw)) {
      return { ok: false, blocked: false, error: '스냅샷은 JSON 객체여야 합니다.' };
    }
    // Escapes such as \u0040 hide a value from the raw-text scan, so scan the decoded text too.
    var decoded;
    try {
      decoded = JSON.stringify(raw);
    } catch (err) {
      return { ok: false, blocked: false, error: '스냅샷 구조가 너무 깊어 검사할 수 없습니다.' };
    }
    findings = scanSensitiveText(decoded);
    if (findings.length > 0) {
      return {
        ok: false,
        blocked: true,
        error: '민감정보 의심 패턴 ' + findings.length + '건이 감지되어 불러오기를 차단했습니다.',
        findings: findings
      };
    }
    if (getOwn(raw, 'schema', '') !== SNAPSHOT_SCHEMA) {
      return { ok: false, blocked: false, error: 'schema 값이 ' + SNAPSHOT_SCHEMA + ' 이어야 합니다.' };
    }
    return { ok: true, snapshot: sanitizeSnapshot(raw) };
  }

  /* ---------- Time helpers (display always in KST) ---------- */

  function pad2(n) {
    return (n < 10 ? '0' : '') + n;
  }

  function parseTime(value) {
    if (typeof value !== 'string') return NaN;
    var s = value.trim();
    if (!s) return NaN;
    // Strict calendar check: Date.parse turns 2026-02-30 into March 2 and reads a time
    // without an offset in the phone's own zone. The sheet and the exporter use KST.
    var m = /^(\d{4})[-\/](\d{1,2})[-\/](\d{1,2})(?:[T ]+(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?)?\s*(Z|KST|[+-]\d{2}:?\d{2})?$/i.exec(s);
    if (!m) return NaN;
    var h = Number(m[4] || 0), mi = Number(m[5] || 0), sec = Number(m[6] || 0);
    var day = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    if (day.getUTCFullYear() !== Number(m[1]) || day.getUTCMonth() !== Number(m[2]) - 1 ||
        day.getUTCDate() !== Number(m[3]) || h > 23 || mi > 59 || sec > 59) return NaN;
    var offset = 9 * 60;
    var zone = (m[7] || 'KST').toUpperCase();
    if (zone === 'Z') offset = 0;
    else if (zone !== 'KST') {
      offset = Number(zone.slice(1, 3)) * 60 + Number(zone.slice(-2));
      if (offset > 14 * 60 || Number(zone.slice(-2)) > 59) return NaN;
      if (zone.charAt(0) === '-') offset = -offset;
    }
    return day.getTime() + ((h * 60 + mi - offset) * 60 + sec) * 1000;
  }

  function refTimeMs(snapshot) {
    var t = snapshot ? parseTime(snapshot.generated_at) : NaN;
    return isNaN(t) ? Date.now() : t;
  }

  function formatKst(ms, withDate) {
    if (isNaN(ms)) return '';
    var d = new Date(ms + 9 * 3600 * 1000);
    var hm = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
    if (!withDate) return hm;
    return pad2(d.getUTCMonth() + 1) + '-' + pad2(d.getUTCDate()) + ' ' + hm;
  }

  function formatAge(ms) {
    if (isNaN(ms) || ms < 0) return '시각 불명';
    var min = Math.floor(ms / 60000);
    if (min < 1) return '방금 전';
    if (min < 60) return min + '분 전';
    var hours = Math.floor(min / 60);
    if (hours < 24) return hours + '시간 전';
    var days = Math.floor(hours / 24);
    if (days < 30) return days + '일 전';
    return Math.floor(days / 30) + '개월 전';
  }

  function nextCommandSuffix(stamp, type) {
    // Counter per (stamp|type): mixing types in the same minute (A -> B -> A) no longer
    // resets A's counter, so the second A still gets -2 instead of duplicating the first id.
    var key = stamp + '|' + type;
    var count = hasOwn(commandSequence, key) ? commandSequence[key] + 1 : 1;
    commandSequence[key] = count;
    return count > 1 ? '-' + count : '';
  }

  function kstParts(date) {
    var d = new Date(date.getTime() + 9 * 3600 * 1000);
    var y = d.getUTCFullYear();
    var mo = pad2(d.getUTCMonth() + 1);
    var da = pad2(d.getUTCDate());
    var hh = pad2(d.getUTCHours());
    var mi = pad2(d.getUTCMinutes());
    return {
      stamp: '' + y + mo + da + '-' + hh + mi,
      created: '' + y + '-' + mo + '-' + da + ' ' + hh + ':' + mi + ' KST'
    };
  }

  /* ---------- Rendering ---------- */

  function buildAgentIndex(snap) {
    var byId = Object.create(null);
    var byName = Object.create(null);
    if (snap && snap.agents) {
      for (var i = 0; i < snap.agents.length; i++) {
        var a = snap.agents[i];
        if (a.id) byId[a.id] = a;
        if (a.name) byName[a.name] = a;
      }
    }
    return { byId: byId, byName: byName };
  }

  // Show "이름 (id)" once; when the name is just the id written again, show it once.
  function agentLabel(a) {
    if (!a.name || a.name === a.id) return a.id || a.name || '이름 없음 AI';
    if (!a.id || a.name.toLowerCase().indexOf(a.id.toLowerCase()) >= 0) return a.name;
    return a.name + ' (' + a.id + ')';
  }

  function staleMs(snap) {
    return snap.stale_hours * HOUR_MS;
  }

  function isStaleAge(age, snap) {
    return !isNaN(age) && age >= 0 && age >= staleMs(snap);
  }

  function staleLabel(snap) {
    var h = snap.stale_hours;
    return h % 24 === 0 ? (h / 24) + '일' : h + '시간';
  }

  function elapsedLabel(ms) {
    return ms >= 24 * HOUR_MS ? Math.floor(ms / (24 * HOUR_MS)) + '일' : Math.floor(ms / HOUR_MS) + '시간';
  }

  function rawNameNote(raw, resolved, idx) {
    var known = idx && hasOwn(idx.byId, resolved) ? idx.byId[resolved].name : '';
    return raw && raw !== resolved && raw !== known ? '시트 표기: ' + raw : '';
  }

  function timeLabel(value, refMs) {
    var t = parseTime(value);
    if (isNaN(t)) return value ? '시각 해석 불가 (' + value + ')' : '시각 미기록';
    if (t > refMs) return '미래 시각 기록 (' + formatKst(t, true) + ' KST) · 집계 제외';
    return formatAge(refMs - t) + ' (' + formatKst(t, true) + ' KST)';
  }

  function labelForAgent(key, idx) {
    if (!key) return '';
    if (hasOwn(idx.byId, key)) {
      var a = idx.byId[key];
      return agentLabel(a);
    }
    if (hasOwn(idx.byName, key)) return key;
    return key;
  }

  function renderSnapshotMeta() {
    var meta = byId('snapshotMeta');
    if (!state.snapshot) {
      setText(meta, '아직 불러온 스냅샷이 없습니다. sample_snapshot.json 파일을 선택하거나 JSON을 붙여넣어 보세요.');
      return;
    }
    var snap = state.snapshot;
    var gms = parseTime(snap.generated_at);
    var parts = [];
    parts.push('스냅샷 시각: ' + (isNaN(gms) ? '미기록' : formatKst(gms, true) + ' KST'));
    parts.push('로컬 기록 · 실시간 연결 미확인');
    parts.push('트랙 ' + snap.tracks.length);
    parts.push('AI ' + snap.agents.length);
    parts.push('업무 ' + snap.tasks.length);
    parts.push('메시지 ' + snap.messages.length);
    parts.push(snap.synthetic ? '합성 샘플' : '합성 아님');
    setText(meta, parts.join(' · '));
    byId('syntheticBanner').hidden = !snap.synthetic;
  }

  function renderGates() {
    var container = byId('gatePills');
    var note = byId('gateNote');
    clearNode(container);
    var snap = state.snapshot;
    if (!snap || !snap.gates) {
      setText(note, '스냅샷을 불러오면 안전 게이트(STOP · origin/main · 비용) 값이 표시됩니다.');
      container.appendChild(el('p', 'empty', '게이트 정보 없음'));
      return;
    }
    var g = snap.gates;
    if (g.stop === true) addPill(container, 'STOP=TRUE', 'tone-ok');
    else if (g.stop === false) addPill(container, 'STOP=FALSE', 'tone-danger');
    else addPill(container, 'STOP 미확인', 'tone-neutral');

    if (g.main_unchanged === true) addPill(container, 'origin/main 무변경' + (g.origin_main ? ' ' + g.origin_main : ''), 'tone-ok');
    else if (g.main_unchanged === false) addPill(container, 'origin/main 변경 감지', 'tone-danger');
    else addPill(container, 'origin/main 미확인', 'tone-neutral');

    if (g.cost_krw === 0) addPill(container, '0원', 'tone-ok');
    else if (g.cost_krw === null) addPill(container, '비용 미확인', 'tone-neutral');
    else addPill(container, '비용 ' + g.cost_krw + '원', 'tone-warn');

    if (snap.synthetic) addPill(container, '합성 샘플', 'tone-warn');
    setText(note, (g.note || '게이트 설명 없음') + ' · 스냅샷 입력값(실시간 확인 아님)');
  }

  function renderTracks() {
    var list = byId('trackList');
    clearNode(list);
    var snap = state.snapshot;
    if (!snap) {
      list.appendChild(el('div', 'empty', '스냅샷을 불러오면 4대 트랙 현황이 표시됩니다.'));
      return;
    }
    if (!snap.tracks.length) {
      list.appendChild(el('div', 'empty', '트랙 데이터가 없습니다.'));
      return;
    }
    var idx = buildAgentIndex(snap);
    var refMs = refTimeMs(snap);
    snap.tracks.forEach(function (t, i) {
      var card = el('article', 'card track-card');
      card.setAttribute('aria-labelledby', 'track-title-' + i);
      var h3 = el('h3');
      h3.id = 'track-title-' + i;
      h3.appendChild(el('span', null, t.name || t.id || '이름 없는 트랙'));
      h3.appendChild(el('span', 'badge tone-' + t.tone, t.status || '상태 없음'));
      card.appendChild(h3);

      var dl = el('dl', 'meta-list');
      addMetaRow(dl, '브랜치', t.branch);
      addMetaRow(dl, '커밋', t.commit);
      addMetaRow(dl, '게이트', t.gate);
      addMetaRow(dl, '담당', labelForAgent(t.owner, idx));
      var ts = parseTime(t.updated_at);
      addMetaRow(dl, '갱신', isNaN(ts) ? t.updated_at : timeLabel(t.updated_at, refMs));
      card.appendChild(dl);
      if (t.note) card.appendChild(el('p', 'meta-line', t.note));
      list.appendChild(card);
    });
  }

  function latestSentFor(agent, snap) {
    var refMs = parseTime(snap.generated_at);
    if (isNaN(refMs)) return NaN;
    var best = parseTime(agent.last_sent_at);
    if (best > refMs) best = NaN;
    // Match only the recorded identifier, not a potentially ambiguous display name.
    var seen = agent.id ? snap.latest_sent['id:' + agent.id] : undefined;
    if (seen !== undefined && seen <= refMs && (isNaN(best) || seen > best)) best = seen;
    return best;
  }

  // An IN_PROGRESS row alone is not evidence that the AI is running.
  function isUnproven(agent, snap) {
    if (agent.state !== 'working') return false;
    var last = latestSentFor(agent, snap);
    return isNaN(last) || isStaleAge(refTimeMs(snap) - last, snap);
  }

  function renderAgents() {
    var summary = byId('agentSummary');
    var list = byId('agentList');
    clearNode(summary);
    clearNode(list);
    var snap = state.snapshot;
    if (!snap) {
      list.appendChild(el('li', 'empty', '스냅샷을 불러오면 AI별 업무 기록과 발신 기록이 표시됩니다.'));
      return;
    }
    var counts = Object.create(null);
    counts.waiting = 0;
    counts.working = 0;
    counts.blocked = 0;
    counts.unknown = 0;
    counts.unproven = 0;
    snap.agents.forEach(function (a) {
      counts[isUnproven(a, snap) ? 'unproven' : a.state] += 1;
    });
    [['waiting', '대기'], ['working', '진행'], ['unproven', '진행 기록 · 최근 발신 없음'], ['blocked', '막힘'], ['unknown', '미확인']].forEach(function (pair) {
      if ((pair[0] === 'unknown' || pair[0] === 'unproven') && counts[pair[0]] === 0) return;
      var card = el('div', 'summary-card');
      card.appendChild(el('span', 'num', counts[pair[0]]));
      card.appendChild(el('span', 'lbl', pair[1]));
      summary.appendChild(card);
    });

    if (!snap.agents.length) {
      list.appendChild(el('li', 'empty', 'AI 데이터가 없습니다.'));
      return;
    }
    var refMs = refTimeMs(snap);
    snap.agents.forEach(function (a) {
      var li = el('li', 'card agent-card');
      var row = el('div', 'row-between');
      row.appendChild(el('strong', null, agentLabel(a)));
      var last = latestSentFor(a, snap);
      var unproven = isUnproven(a, snap);
      row.appendChild(el('span', 'badge ' + (unproven ? 'tone-neutral' : STATE_TONES[a.state]),
        '업무 ' + STATE_LABELS[a.state] + (unproven ? ' 기록 · 최근 발신 없음' : ' 기록')));
      li.appendChild(row);
      if (IDENTITY_LABELS[a.identity]) {
        li.appendChild(el('p', 'notice-line', IDENTITY_LABELS[a.identity] +
          (a.candidates.length ? ' · 후보: ' + a.candidates.join(', ') : '') + ' · 자동으로 합치지 않음'));
      }
      if (a.registry_rows > 1) {
        li.appendChild(el('p', 'notice-line', 'AGENTS에 같은 id가 ' + a.registry_rows + '행 있음 · 마지막 행을 표시'));
      }
      if (a.counts) {
        var recorded = a.counts.OPEN + a.counts.IN_PROGRESS + a.counts.BLOCKED + a.counts.DONE + a.other_count;
        li.appendChild(el('p', 'meta-line', '업무 기록: 완료 ' + a.counts.DONE + ' / ' + recorded + '행 · 진행 ' +
          a.counts.IN_PROGRESS + ' · 대기 ' + a.counts.OPEN + ' · 막힘 ' + a.counts.BLOCKED + (a.other_count ? ' · 기타(승인 대기 등) ' + a.other_count : '')));
      }
      if (a.current.length) {
        var cur = el('ul', 'mini-list');
        a.current.forEach(function (c) {
          cur.appendChild(el('li', null, '[' + (c.status || '상태 없음') + '] ' + c.id + ' ' + c.title));
        });
        li.appendChild(cur);
        if (a.open_task_count !== null && a.open_task_count > a.current.length) {
          li.appendChild(el('p', 'meta-line', '외 미완료 ' + (a.open_task_count - a.current.length) + '건'));
        }
      }
      if (a.role) li.appendChild(el('p', 'meta-line', '역할: ' + a.role));
      var lastText = isNaN(last)
        ? '마지막 발신 기록: 미확인'
        : ('마지막 발신 기록: ' + formatAge(refMs - last) + ' (' + formatKst(last, true) + ' KST' +
          (a.last_sent_date_only && last === parseTime(a.last_sent_at) ? ' · 날짜만 기록됨' : '') + ')');
      li.appendChild(el('p', 'meta-line', lastText));
      if (!isNaN(last) && isStaleAge(refMs - last, snap)) {
        li.appendChild(el('p', 'notice-line', '발신 기록 ' + snap.stale_hours + '시간 이상 경과 · 현재 활동 미확인'));
      }
      var registered = a.connection_registered;
      var verified = parseTime(a.last_verified_at);
      var captured = parseTime(snap.generated_at);
      var verifiedText = isNaN(verified) || isNaN(captured) || verified > captured
        ? '미확인' : formatKst(verified, true) + ' KST';
      li.appendChild(el('p', 'meta-line', '연결 등록 기록: ' +
        (registered === true ? '예' : registered === false ? '아니오' : '미확인') +
        ' · 확인 시각: ' + verifiedText));
      if (a.note) li.appendChild(el('p', 'meta-line', a.note));
      li.setAttribute('aria-label', agentLabel(a) + ' 업무 기록 ' + STATE_LABELS[a.state] + (unproven ? ', 최근 발신 없음' : ''));
      list.appendChild(li);
    });
  }

  function renderTasks() {
    var summary = byId('staleSummary');
    var list = byId('taskList');
    clearNode(list);
    var snap = state.snapshot;
    if (!snap) {
      setText(summary, '');
      list.appendChild(el('li', 'empty', '스냅샷을 불러오면 업무와 오래된 업무가 표시됩니다.'));
      return;
    }
    var refMs = refTimeMs(snap);
    var idx = buildAgentIndex(snap);
    var items = snap.tasks.map(function (t) {
      var ms = usableTime(t.updated_at, refMs);
      return { task: t, ms: ms, age: isNaN(ms) ? NaN : refMs - ms };
    });
    items.sort(function (a, b) {
      var aStale = isStaleAge(a.age, snap);
      var bStale = isStaleAge(b.age, snap);
      if (aStale !== bStale) return aStale ? -1 : 1;
      var bv = isNaN(b.ms) ? -Infinity : b.ms;
      var av = isNaN(a.ms) ? -Infinity : a.ms;
      if (bv === av) return 0;
      return bv > av ? 1 : -1;
    });
    var staleCount = 0;
    items.forEach(function (it) {
      if (isStaleAge(it.age, snap)) staleCount += 1;
    });
    var label = staleLabel(snap);
    setText(byId('taskHeading'), '업무 — ' + label + ' 이상 오래된 업무 강조');
    var total = snap.totals.rows;
    var shownNote = total !== null && total > items.length ? ' · 시트 전체 ' + total + '건 중 최근 ' + items.length + '건 표시' : '';
    setText(summary, label + ' 이상 오래된 업무 ' + staleCount + '건 / 전체 ' + items.length + '건 (스냅샷 시각 기준)' + shownNote);
    if (!items.length) {
      list.appendChild(el('li', 'empty', '업무 데이터가 없습니다.'));
      return;
    }
    items.forEach(function (it) {
      var t = it.task;
      var stale = isStaleAge(it.age, snap);
      var li = el('li', 'card task-card' + (stale ? ' is-stale' : ''));
      var row = el('div', 'row-between');
      row.appendChild(el('strong', 'task-title', t.title || '(제목 없음) ' + t.id));
      if (stale) row.appendChild(el('span', 'badge tone-danger', label + '+ · ' + elapsedLabel(it.age) + ' 경과'));
      else row.appendChild(el('span', 'badge tone-neutral', t.status || '상태 없음'));
      li.appendChild(row);
      if (t.duplicate_count > 1) {
        var fields = t.conflict_fields.map(function (f) { return CONFLICT_LABELS[f]; });
        li.appendChild(el('p', 'notice-line', '업무 ID 중복 ' + t.duplicate_count + '행' +
          (fields.length ? ' · 서로 다름: ' + fields.join('·') : ' · 내용 동일') + ' · 원본 확인 필요'));
      }
      var meta = [];
      if (t.id) meta.push(t.id);
      meta.push('담당: ' + (labelForAgent(t.owner, idx) || '미지정'));
      meta.push('상태: ' + (t.status || '미기록'));
      var ownerNote = rawNameNote(t.owner_raw, t.owner, idx);
      if (ownerNote) meta.push(ownerNote);
      meta.push('갱신: ' + timeLabel(t.updated_at, refMs));
      li.appendChild(el('p', 'meta-line', meta.join(' · ')));
      list.appendChild(li);
    });
  }

  function renderMessages() {
    var list = byId('messageList');
    clearNode(list);
    var snap = state.snapshot;
    if (!snap) {
      list.appendChild(el('li', 'empty', '스냅샷을 불러오면 최근 메시지가 표시됩니다.'));
      return;
    }
    var idx = buildAgentIndex(snap);
    var refMs = refTimeMs(snap);
    var items = snap.messages.map(function (m) {
      return { msg: m, ms: usableTime(m.time, refMs) };
    });
    items.sort(function (a, b) {
      var bv = isNaN(b.ms) ? -Infinity : b.ms;
      var av = isNaN(a.ms) ? -Infinity : a.ms;
      if (bv === av) return 0;
      return bv > av ? 1 : -1;
    });
    var dated = items.filter(function (it) { return !isNaN(it.ms); });
    var undated = items.filter(function (it) { return isNaN(it.ms); });
    var shown = dated.slice(0, MESSAGE_LIMIT);
    if (!items.length) {
      list.appendChild(el('li', 'empty', '메시지 데이터가 없습니다.'));
      return;
    }
    if (undated.length) {
      shown.push(null);
      shown = shown.concat(undated.slice(0, MESSAGE_LIMIT));
    }
    shown.forEach(function (it) {
      if (!it) {
        list.appendChild(el('li', 'notice-line', '시각이 미래이거나 확인되지 않은 메시지 ' + undated.length + '건 — 최근 메시지로 치지 않음'));
        return;
      }
      var m = it.msg;
      var li = el('li', 'card message-card');
      var row = el('div', 'row-between');
      row.appendChild(el('strong', null, labelForAgent(m.sender, idx) || m.sender || '보낸이 미기록'));
      row.appendChild(el('span', 'meta-line', isNaN(it.ms) ? timeLabel(m.time, refMs) : formatKst(it.ms, true) + ' KST'));
      li.appendChild(row);
      var senderNote = rawNameNote(m.sender_raw, m.sender, idx);
      if (senderNote) li.appendChild(el('p', 'meta-line', senderNote));
      if (m.subject) li.appendChild(el('p', 'msg-subject', m.subject));
      if (m.text) li.appendChild(el('p', 'msg-text', m.text));
      list.appendChild(li);
    });
  }

  function countText(value, unit) {
    return value === null ? '미확인' : value + unit;
  }

  function addSummaryCard(parent, value, label, tone, target) {
    var card = el('a', 'summary-card' + (tone ? ' ' + tone : ''));
    card.setAttribute('href', '#' + target);
    card.appendChild(el('span', 'num', value));
    card.appendChild(el('span', 'lbl', label));
    parent.appendChild(card);
  }

  function renderOverview() {
    var grid = byId('overviewGrid');
    var alerts = byId('overviewAlerts');
    var note = byId('overviewNote');
    clearNode(grid);
    clearNode(alerts);
    var snap = state.snapshot;
    if (!snap) {
      setText(note, '스냅샷을 불러오면 업무·승인·비용 요약이 표시됩니다.');
      return;
    }
    var t = snap.totals;
    addSummaryCard(grid, countText(t.approvals, '건'), '승인 필요', t.approvals ? 'tone-warn' : '', 'approvalSection');
    addSummaryCard(grid, countText(t.in_progress, '건'), '진행 기록', '', 'taskSection');
    addSummaryCard(grid, countText(t.open, '건'), '대기', '', 'taskSection');
    addSummaryCard(grid, countText(t.blocked, '건'), '막힘', t.blocked ? 'tone-danger' : '', 'taskSection');
    addSummaryCard(grid, countText(t.done, '건'), '완료 기록', '', 'taskSection');
    var hasCost = t.cost_rows !== null && t.cost_rows > 0;
    addSummaryCard(grid, hasCost ? countText(t.cost_total, '원') : '미확인',
      '기록된 비용' + (hasCost && t.cost_unknown ? ' (미확인 ' + t.cost_unknown + '건 별도)' : ''),
      hasCost && t.cost_total > 0 ? 'tone-danger' : '', 'reportSection');

    var lines = [];
    if (t.duplicate_ids) lines.push('업무 ID 중복 ' + t.duplicate_ids + '개 (상태 상충 ' + countText(t.status_conflicts, '개') + ') — 합치지 않고 표시만 함');
    if (t.unresolved) lines.push('어느 AI인지 확정하지 못한 이름 ' + t.unresolved + '개');
    if (t.future_tasks || t.future_messages) lines.push('미래 시각 기록: 업무 ' + (t.future_tasks || 0) + '건 · 메시지 ' + (t.future_messages || 0) + '건 — 활동·경과 집계에서 제외');
    if (hasCost && t.cost_unknown) lines.push('비용 칸을 읽을 수 없는 보고 ' + t.cost_unknown + '건 — 0원으로 간주하지 않음');
    if (t.omitted_agents) lines.push('표시 상한으로 숨긴 AI 이름 ' + t.omitted_agents + '개');
    if (t.other) lines.push('표준 상태가 아닌 업무 ' + t.other + '건');
    lines.forEach(function (line) { alerts.appendChild(el('li', null, line)); });
    setText(note, t.rows === null
      ? '이 스냅샷에는 전체 집계가 없습니다. 최신 변환기로 다시 만드세요.'
      : '업무 ' + t.rows + '행 · 고유 ID ' + countText(t.unique, '개') + ' · 완료 기록 ' + countText(t.done, '행') +
        '. 시트에 적힌 건수이며 추정 진행률이나 실시간 실행 상태가 아닙니다.');
  }

  function renderSummaryList(listId, items, emptyText, build) {
    var list = byId(listId);
    clearNode(list);
    if (!state.snapshot) {
      list.appendChild(el('li', 'empty', '스냅샷을 불러오면 표시됩니다.'));
      return;
    }
    if (!items.length) {
      list.appendChild(el('li', 'empty', emptyText));
      return;
    }
    var idx = buildAgentIndex(state.snapshot);
    var refMs = refTimeMs(state.snapshot);
    items.forEach(function (item) {
      var li = el('li', 'card');
      build(li, item, idx, refMs);
      list.appendChild(li);
    });
  }

  function renderIntegrity(snap) {
    var box = byId('integrityDetails');
    var count = snap ? snap.duplicates.length + snap.unresolved.length : 0;
    box.hidden = count === 0;
    renderSummaryList('duplicateList', snap ? snap.duplicates : [], '중복된 업무 ID가 없습니다.', function (li, d) {
      li.appendChild(el('strong', null, d.id));
      li.appendChild(el('p', 'meta-line', countText(d.rows, '행') + ' · ' + (d.fields.length
        ? '서로 다름: ' + d.fields.map(function (f) { return CONFLICT_LABELS[f]; }).join('·') : '내용 동일') +
        (d.statuses.length ? ' · 상태: ' + d.statuses.join(' / ') : '')));
    });
    renderSummaryList('unresolvedList', snap ? snap.unresolved : [], '확정하지 못한 이름이 없습니다.', function (li, u) {
      li.appendChild(el('strong', null, u.name));
      li.appendChild(el('p', 'meta-line', u.candidates.length ? '후보: ' + u.candidates.join(', ') : '등록표에 후보 없음'));
    });
  }

  function renderResults() {
    var snap = state.snapshot;
    renderIntegrity(snap);
    renderSummaryList('approvalList', snap ? snap.approvals : [],
      snap && snap.totals.approvals === null
        ? '승인 요청 정보가 없는 스냅샷입니다(미확인).'
        : '명시적으로 등록된 승인 요청이 없습니다. 메시지 본문의 승인 언급은 세지 않습니다.',
      function (li, a, idx, refMs) {
        li.appendChild(el('strong', null, a.text || a.id));
        if (a.withdrawn) li.appendChild(el('p', 'notice-line', '요청자가 철회했다고 기록함 · 사용자 확인 전까지 표시'));
        li.appendChild(el('p', 'meta-line', a.id + ' · 요청: ' + (labelForAgent(a.requester, idx) || '미기록') +
          ' · ' + timeLabel(a.time, refMs)));
      });
    if (snap && snap.totals.approvals !== null && snap.totals.approvals > snap.approvals.length) {
      byId('approvalList').appendChild(el('li', 'notice-line', '외 ' + (snap.totals.approvals - snap.approvals.length) +
        '건 더 있음 — 시트에서 확인하세요.'));
    }
    renderSummaryList('reportList', snap ? snap.reports : [], 'REPORT 입력이 없는 스냅샷입니다.', function (li, r, idx, refMs) {
      li.appendChild(el('strong', null, r.title || r.id));
      li.appendChild(el('p', 'meta-line', r.id + ' · ' + (labelForAgent(r.author, idx) || '작성자 미기록') + ' · ' + timeLabel(r.time, refMs)));
      li.appendChild(el('p', 'meta-line', '본문에 나온 판정 단어: ' + (r.words.length ? r.words.join(', ') : '없음') +
        ' · 비용 기록: ' + (r.cost === null ? '미확인' : r.cost + '원')));
    });
    renderSummaryList('outputList', snap ? snap.outputs : [], '결과물 위치가 기록된 업무가 없습니다.', function (li, o, idx, refMs) {
      li.appendChild(el('strong', null, o.ref));
      li.appendChild(el('p', 'meta-line', o.task_id + ' · ' + (labelForAgent(o.owner, idx) || '담당 미기록') +
        ' · 업무 상태 ' + (o.status || '미기록') + ' · ' + timeLabel(o.time, refMs)));
    });
  }

  function renderAll() {
    renderOverview();
    renderResults();
    renderGates();
    renderTracks();
    renderAgents();
    renderTasks();
    renderMessages();
    renderSnapshotMeta();
    renderCommandTargets();
  }

  /* ---------- Freshness / refresh timer ---------- */

  function updateRefreshLabels() {
    var next = byId('nextRefresh');
    var last = byId('lastRefresh');
    if (state.nextRefreshAt && state.rawText) {
      var remain = Math.max(0, state.nextRefreshAt - Date.now());
      var m = Math.floor(remain / 60000);
      var s = Math.floor((remain % 60000) / 1000);
      setText(next, pad2(m) + ':' + pad2(s));
    } else {
      setText(next, '대기');
    }
    setText(last, state.lastRefreshAt ? formatKst(state.lastRefreshAt, true) + ' KST' : '없음');
  }

  function scheduleRefreshTimer() {
    if (state.refreshTimer) clearInterval(state.refreshTimer);
    state.refreshTimer = null;
    if (!state.rawText) return;
    state.refreshTimer = setInterval(function () {
      refreshNow('auto');
    }, REFRESH_INTERVAL_MS);
  }

  function refreshNow(reason) {
    if (!state.rawText) {
      if (reason === 'manual') setText(byId('loadStatus'), '먼저 스냅샷을 불러오세요.');
      updateRefreshLabels();
      return false;
    }
    var result = parseSnapshotText(state.rawText);
    var now = Date.now();
    state.lastRefreshAt = now;
    state.nextRefreshAt = now + REFRESH_INTERVAL_MS;
    if (result.ok) {
      state.snapshot = result.snapshot;
      state.refreshCount += 1;
      renderAll();
      updateRefreshLabels();
      scheduleRefreshTimer();
      announce('로컬 스냅샷 재파싱 완료 — ' + state.refreshCount + '회차 갱신');
      return true;
    }
    updateRefreshLabels();
    scheduleRefreshTimer();
    announce('자동 갱신 차단: ' + result.error);
    return false;
  }

  /* ---------- Snapshot loading ---------- */

  function renderBlocked(findings) {
    var banner = byId('blockedBanner');
    clearNode(banner);
    banner.appendChild(el('strong', null, '민감정보 의심 패턴 ' + findings.length + '건이 감지되어 불러오기를 차단했습니다.'));
    var ul = el('ul');
    findings.forEach(function (f) {
      ul.appendChild(el('li', null, f.label + ' · ' + f.preview));
    });
    banner.appendChild(ul);
    banner.appendChild(el('p', 'meta-line', '원문 값은 표시하지 않았고, 이 스냅샷은 화면에 반영하지 않았습니다.'));
    banner.hidden = false;
  }

  function hideBlocked() {
    var banner = byId('blockedBanner');
    banner.hidden = true;
    clearNode(banner);
  }

  function renderLoadFailure(result) {
    setText(byId('loadStatus'), result.error);
    if (result.blocked) renderBlocked(result.findings || []);
    else hideBlocked();
  }

  function loadSnapshotText(text, sourceLabel) {
    var result = parseSnapshotText(text);
    if (!result.ok) {
      renderLoadFailure(result);
      if (result.blocked) {
        var ta = byId('snapshotInput');
        if (ta) ta.value = '';
        var fi = byId('snapshotFile');
        if (fi) fi.value = '';
      }
      return result;
    }
    var now = Date.now();
    state.rawText = text;
    state.snapshot = result.snapshot;
    state.loadedAt = now;
    state.lastRefreshAt = now;
    state.nextRefreshAt = now + REFRESH_INTERVAL_MS;
    state.refreshCount = 0;
    state.targetSignature = '';
    invalidateCommand();
    hideBlocked();
    var snap = result.snapshot;
    setText(byId('loadStatus'), '불러오기 완료: 트랙 ' + snap.tracks.length + ' · AI ' + snap.agents.length +
      ' · 업무 ' + snap.tasks.length + ' · 메시지 ' + snap.messages.length +
      (sourceLabel ? ' (' + sourceLabel + ')' : ''));
    renderAll();
    updateRefreshLabels();
    scheduleRefreshTimer();
    announce('스냅샷을 불러왔습니다. 5분마다 로컬 텍스트를 다시 읽습니다.');
    return result;
  }

  /* ---------- Command 1-line generator (copy only) ---------- */

  function renderCommandTargets() {
    var select = byId('commandTarget');
    if (!select) return;
    var snap = state.snapshot;
    var agents = snap ? snap.agents : [];
    var sig = 'ids:' + agents.map(function (a) { return a.id; }).join('|');
    if (sig === state.targetSignature && select.options.length > 0) return;
    var current = select.value || 'ALL';
    clearNode(select);
    var allOpt = el('option', null, 'ALL (전체)');
    allOpt.value = 'ALL';
    select.appendChild(allOpt);
    agents.forEach(function (a) {
      if (!a.id || /^(all|user)$/i.test(a.id)) return;
      var opt = el('option', null, agentLabel(a));
      opt.value = a.id;
      select.appendChild(opt);
    });
    var found = false;
    for (var i = 0; i < select.options.length; i++) {
      if (select.options[i].value === current) { found = true; break; }
    }
    select.value = found ? current : 'ALL';
    state.targetSignature = sig;
  }

  function renderCommandTypes() {
    var select = byId('commandType');
    if (!select) return;
    clearNode(select);
    Object.keys(COMMAND_TYPES).forEach(function (key) {
      var opt = el('option', null, COMMAND_TYPES[key].label);
      opt.value = key;
      select.appendChild(opt);
    });
    select.value = 'STATUS_CHECK';
  }

  function updateCommandFields() {
    var type = byId('commandType').value;
    var def = hasOwn(COMMAND_TYPES, type) ? COMMAND_TYPES[type] : COMMAND_TYPES.STATUS_CHECK;
    var assigneeField = byId('fieldAssignee');
    var mergeField = byId('fieldMergeRef');
    var detailLabel = byId('commandDetailLabel');
    var detail = byId('commandDetail');
    assigneeField.hidden = !def.needsAssignee;
    mergeField.hidden = !def.needsMergeRef;
    setText(detailLabel, def.detailLabel);
    detail.required = !def.detailOptional;
  }

  function readCommandForm() {
    var input = Object.create(null);
    input.type = String(byId('commandType').value || '');
    input.target = String(byId('commandTarget').value || 'ALL');
    input.assignee = String(byId('commandAssignee').value || '');
    input.mergeRef = String(byId('mergeRef').value || '');
    input.detail = String(byId('commandDetail').value || '');
    return input;
  }

  function buildCommand(input, now) {
    var src = isRecord(input) ? input : {};
    var type = cleanText(getOwn(src, 'type', ''), 24).toUpperCase();
    if (!hasOwn(COMMAND_TYPES, type)) {
      return { ok: false, error: '명령 종류를 선택하세요.' };
    }
    var target = cleanText(getOwn(src, 'target', 'ALL'), 200) || 'ALL'; // longer than allowed, so an over-long id is rejected, not cut
    if (!/^[A-Za-z0-9][A-Za-z0-9._\-]{0,39}$/.test(target)) {
      return { ok: false, error: '대상(target_id)은 영문·숫자·._- 조합 40자 이하만 쓸 수 있습니다.' };
    }
    var detail = cleanText(getOwn(src, 'detail', ''), 400);
    var mergeRef = cleanText(getOwn(src, 'mergeRef', ''), 200);
    var assignee = cleanText(getOwn(src, 'assignee', ''), 200);
    if (assignee.length > 60) return { ok: false, error: '담당 AI 이름은 60자 이하로 입력하세요.' };

    if (type === 'APPROVE_MERGE') {
      if (!mergeRef) return { ok: false, error: '브랜치@커밋을 입력하세요. 예: feat/example@b2cbefc' };
      if (!/^[^\s@]{1,80}@[^\s@]{4,40}$/.test(mergeRef)) {
        return { ok: false, error: '브랜치@커밋 형식이 아닙니다. 예: feat/example@b2cbefc' };
      }
    }
    if (type === 'ASSIGN_TASK') {
      if (!assignee) return { ok: false, error: '담당 AI를 입력하세요.' };
      if (!detail) return { ok: false, error: '과제 내용을 입력하세요.' };
    }
    if (type === 'CUSTOM' && !detail) {
      return { ok: false, error: '한 줄 명령 내용을 입력하세요.' };
    }

    var body;
    if (type === 'STATUS_CHECK') {
      body = '[사용자 명령] STATUS_CHECK — 현재 현황과 막힌 업무를 알려줘.' + (detail ? ' ' + detail : '');
    } else if (type === 'PAUSE_ALL') {
      body = '[사용자 명령] PAUSE_ALL — 전체 즉시 일시정지.' + (detail ? ' 사유: ' + detail : '');
    } else if (type === 'APPROVE_MERGE') {
      body = '[사용자 명령] APPROVE_MERGE ' + mergeRef + (detail ? ' — ' + detail : '');
    } else if (type === 'ASSIGN_TASK') {
      body = '[사용자 명령] ASSIGN_TASK → ' + assignee + ': ' + detail;
    } else {
      body = '[사용자 명령] ' + detail;
    }
    body = body.replace(/\s+/g, ' ').trim().slice(0, 600);

    var t = kstParts(now instanceof Date ? now : new Date());
    // Repeated same-minute, same-type builds get a -2, -3 ... suffix so msg_id and
    // dedup_key stay unique; the first build keeps the original format (PKL3 C-13).
    var suffix = nextCommandSuffix(t.stamp, type);
    var row = Object.create(null);
    row.msg_id = 'USER-MSG-' + t.stamp + '-' + type + suffix;
    row.created_at = t.created;
    row.sender_id = 'user';
    row.target_id = target;
    row.research_id = 'COMMAND_CENTER';
    row.msg_type = 'USER';
    row.content = body;
    row.round_count = '0';
    row.dedup_key = 'user-msg-' + t.stamp + '-' + type.toLowerCase() + suffix;

    return {
      ok: true,
      type: type,
      row: row,
      jsonLine: JSON.stringify(row),
      tsvLine: [
        row.msg_id, row.created_at, row.sender_id, row.target_id, row.research_id,
        row.msg_type, row.content, row.round_count, row.dedup_key
      ].join('\t')
    };
  }

  function showCommandError(message) {
    var node = byId('commandError');
    if (message) {
      setText(node, message);
      node.hidden = false;
    } else {
      setText(node, '');
      node.hidden = true;
    }
  }

  function invalidateCommand() {
    state.pendingCommand = null;
    state.confirmedCommand = null;
    byId('commandConfirmBtn').disabled = true;
    byId('commandPreview').hidden = true;
    byId('commandOutput').hidden = true;
    showCommandError('');
    setText(byId('copyStatus'), '');
  }

  function handleCommandPreview() {
    var built = buildCommand(readCommandForm(), new Date());
    if (!built.ok) {
      invalidateCommand();
      showCommandError(built.error);
      return;
    }
    showCommandError('');
    state.pendingCommand = built;
    state.confirmedCommand = null;
    var meta = byId('commandPreviewMeta');
    clearNode(meta);
    addMetaRow(meta, '명령 종류', built.type);
    addMetaRow(meta, 'msg_id', built.row.msg_id);
    addMetaRow(meta, 'sender_id', built.row.sender_id);
    addMetaRow(meta, 'target_id', built.row.target_id);
    addMetaRow(meta, 'research_id', built.row.research_id);
    addMetaRow(meta, 'msg_type', built.row.msg_type);
    setText(byId('commandPreviewText'), built.row.content);
    byId('commandPreview').hidden = false;
    byId('commandOutput').hidden = true;
    byId('commandConfirmBtn').disabled = false;
    setText(byId('copyStatus'), '');
    byId('commandPreview').focus();
  }

  function handleCommandConfirm() {
    if (!state.pendingCommand) {
      showCommandError('먼저 1단계 미리보기를 만드세요.');
      return;
    }
    var built = state.pendingCommand;
    state.confirmedCommand = built;
    setText(byId('commandJsonOutput'), built.jsonLine);
    setText(byId('commandTsvOutput'), built.tsvLine);
    byId('commandOutput').hidden = false;
    setText(byId('copyStatus'), '확정됨 — 아래 복사 버튼은 클립보드로만 복사합니다.');
    byId('commandOutput').focus();
  }

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', 'readonly');
    ta.className = 'visually-hidden-copy';
    document.body.appendChild(ta);
    var ok = false;
    try {
      ta.select();
      ok = document.execCommand('copy');
    } catch (err) {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  function copyText(text, label) {
    var status = byId('copyStatus');
    if (!text) {
      setText(status, '복사할 내용이 없습니다.');
      return;
    }
    function finish(ok) {
      setText(status, ok
        ? (label + ' 복사됨 — 시트에는 자동 전송되지 않습니다.')
        : '복사 실패 — 아래 텍스트를 길게 눌러 직접 복사하세요.');
    }
    var nav = window.navigator;
    if (nav && nav.clipboard && typeof nav.clipboard.writeText === 'function') {
      nav.clipboard.writeText(text).then(function () { finish(true); }, function () { finish(fallbackCopy(text)); });
    } else {
      finish(fallbackCopy(text));
    }
  }

  /* ---------- Wiring ---------- */

  function init() {
    renderCommandTypes();
    updateCommandFields();
    renderAll();
    updateRefreshLabels();
    var embedded = byId('embeddedSnapshot');
    if (embedded && embedded.textContent && embedded.textContent.trim()) {
      if (loadSnapshotText(embedded.textContent, '페이지에 포함된 스냅샷').ok) byId('snapshotDetails').open = false;
    }

    byId('commandType').addEventListener('change', function () {
      updateCommandFields();
      invalidateCommand();
    });
    byId('commandForm').addEventListener('input', function () {
      invalidateCommand();
    });
    byId('commandForm').addEventListener('submit', function (ev) {
      ev.preventDefault();
      handleCommandPreview();
    });
    byId('commandConfirmBtn').addEventListener('click', handleCommandConfirm);
    byId('commandResetBtn').addEventListener('click', function () {
      byId('commandAssignee').value = '';
      byId('mergeRef').value = '';
      byId('commandDetail').value = '';
      byId('commandType').value = 'STATUS_CHECK';
      byId('commandTarget').value = 'ALL';
      updateCommandFields();
      invalidateCommand();
    });
    byId('copyJsonBtn').addEventListener('click', function () {
      copyText(state.confirmedCommand ? state.confirmedCommand.jsonLine : '', 'JSON 1줄');
    });
    byId('copyTsvBtn').addEventListener('click', function () {
      copyText(state.confirmedCommand ? state.confirmedCommand.tsvLine : '', '텍스트 1줄');
    });

    byId('snapshotLoadBtn').addEventListener('click', function () {
      loadSnapshotText(byId('snapshotInput').value, '텍스트 붙여넣기');
    });
    byId('snapshotClearBtn').addEventListener('click', function () {
      byId('snapshotInput').value = '';
      setText(byId('loadStatus'), '입력창을 비웠습니다. 이미 불러온 스냅샷은 유지됩니다.');
    });
    byId('snapshotFile').addEventListener('change', function (ev) {
      var input = ev.target;
      var file = input.files && input.files[0];
      if (!file) return;
      if (file.size > MAX_SNAPSHOT_BYTES) {
        renderLoadFailure({ ok: false, blocked: false, error: '파일이 너무 큽니다 (최대 1.5MB).' });
        input.value = '';
        return;
      }
      if (typeof FileReader === 'undefined') {
        renderLoadFailure({ ok: false, blocked: false, error: '이 브라우저에서는 파일 읽기를 지원하지 않습니다.' });
        return;
      }
      var reader = new FileReader();
      reader.onload = function () {
        var text = typeof reader.result === 'string' ? reader.result : '';
        loadSnapshotText(text, '파일: ' + cleanText(file.name, 80));
        input.value = '';
      };
      reader.onerror = function () {
        renderLoadFailure({ ok: false, blocked: false, error: '파일을 읽지 못했습니다.' });
        input.value = '';
      };
      reader.readAsText(file);
    });

    byId('manualRefreshBtn').addEventListener('click', function () {
      refreshNow('manual');
    });

    state.tickTimer = setInterval(updateRefreshLabels, 1000);
    document.addEventListener('visibilitychange', function () {
      if (document.visibilityState === 'visible' && state.nextRefreshAt && Date.now() >= state.nextRefreshAt) {
        refreshNow('visibility');
      } else {
        updateRefreshLabels();
      }
    });
  }

  window.CommandCenterMobile = {
    REFRESH_INTERVAL_MS: REFRESH_INTERVAL_MS,
    STALE_AFTER_MS: DEFAULT_STALE_HOURS * HOUR_MS,
    SNAPSHOT_SCHEMA: SNAPSHOT_SCHEMA,
    parseSnapshotText: parseSnapshotText,
    scanSensitiveText: scanSensitiveText,
    redactSensitive: redactSensitive,
    buildCommand: buildCommand,
    loadSnapshotText: loadSnapshotText,
    refreshNow: refreshNow,
    getState: function () { return state; }
  };

  init();
})();
