/**
 * bridge_gas_mocks.js — bridge/Code.gs (v1.4.2) 회귀 테스트용 가짜 Apps Script 서비스.
 * 테스트 전용(배포용 아님). 실제 시트 ID·키·토큰·해시 값은 포함하지 않는다.
 */
var __state = null;

function __defaultState() {
  return {
    spreadsheetId: 'test-sheet-id',
    sheets: {},
    sheetOrder: [],
    ss: null,
    props: {},
    sleeps: [],
    logs: [],
    lockHeld: false,
    lockAlwaysFail: false,
    lockCalls: 0,
    cache: {},
    cacheTtl: {},
    cacheCalls: [],
    cacheDownFactory: false,
    cacheDownGet: false,
    cacheDownPut: false,
    uuid: 0,
    setPropertyFailKey: null,
    truncatePropertyKey: null,
    truncatePropertyLength: 0,
    propertySetLog: []
  };
}

function __rowNonEmpty(r) {
  if (!r) return false;
  for (var i = 0; i < r.length; i++) {
    if (r[i] !== '' && r[i] !== null && r[i] !== undefined) return true;
  }
  return false;
}

function __Sheet(name) { this.name = name; this._v = []; }
__Sheet.prototype.getName = function () { return this.name; };
__Sheet.prototype.getLastRow = function () {
  var last = 0;
  for (var i = 0; i < this._v.length; i++) if (__rowNonEmpty(this._v[i])) last = i + 1;
  return last;
};
__Sheet.prototype.getLastColumn = function () {
  var last = 0;
  for (var i = 0; i < this._v.length; i++) {
    var r = this._v[i];
    if (!r) continue;
    for (var j = r.length - 1; j >= 0; j--) {
      if (r[j] !== '' && r[j] !== null && r[j] !== undefined) { if (j + 1 > last) last = j + 1; break; }
    }
  }
  return last;
};
__Sheet.prototype.getDataRange = function () {
  return this.getRange(1, 1, Math.max(this.getLastRow(), 1), Math.max(this.getLastColumn(), 1));
};
__Sheet.prototype.getRange = function (a, b, c, d) {
  if (typeof a === 'string') {
    var s = String(a).trim().toUpperCase();
    if (s.indexOf('!') >= 0) s = s.split('!')[1];
    var parts = s.split(':');
    var m1 = /^([A-Z]+)(\d+)$/.exec(parts[0]);
    if (!m1) throw new Error('Invalid A1: ' + a);
    var colToNum = function (letters) { var n = 0; for (var i = 0; i < letters.length; i++) n = n * 26 + (letters.charCodeAt(i) - 64); return n; };
    var c1 = colToNum(m1[1]), r1 = parseInt(m1[2], 10);
    if (parts.length === 1) return new __Range(this, r1, c1, 1, 1);
    var m2 = /^([A-Z]+)(\d+)$/.exec(parts[1]);
    var m2b = /^([A-Z]+)$/.exec(parts[1]);
    if (m2) return new __Range(this, r1, c1, Math.max(parseInt(m2[2], 10) - r1 + 1, 1), Math.max(colToNum(m2[1]) - c1 + 1, 1));
    if (m2b) return new __Range(this, r1, c1, 1000, Math.max(colToNum(m2b[1]) - c1 + 1, 1));
    throw new Error('Invalid A1 end: ' + a);
  }
  if (c === undefined) return new __Range(this, a, b, 1, 1);
  return new __Range(this, a, b, c, d);
};

function __Range(sheet, row, col, nr, nc) { this.sheet = sheet; this.row = row; this.col = col; this.nr = nr; this.nc = nc; }
__Range.prototype.getValues = function () {
  var out = [];
  for (var i = 0; i < this.nr; i++) {
    var rr = [];
    for (var j = 0; j < this.nc; j++) {
      var r = this.sheet._v[this.row - 1 + i];
      rr.push(r && r[this.col - 1 + j] !== undefined ? r[this.col - 1 + j] : '');
    }
    out.push(rr);
  }
  return out;
};
__Range.prototype.setValues = function (mat) {
  if (!Array.isArray(mat) || mat.length !== this.nr) throw new Error('setValues row mismatch');
  for (var i = 0; i < this.nr; i++) {
    if (!Array.isArray(mat[i]) || mat[i].length !== this.nc) throw new Error('setValues col mismatch');
  }
  for (var r = 0; r < this.nr; r++) {
    var ri = this.row - 1 + r;
    while (this.sheet._v.length <= ri) this.sheet._v.push([]);
    var rowArr = this.sheet._v[ri];
    for (var j = 0; j < this.nc; j++) rowArr[this.col - 1 + j] = mat[r][j];
  }
  return this;
};
__Range.prototype.setValue = function (v) { return this.setValues([[v]]); };
__Range.prototype.getValue = function () { return this.getValues()[0][0]; };

function __Spreadsheet() {}
__Spreadsheet.prototype.getSheetByName = function (name) { return __state.sheets[name] || null; };
__Spreadsheet.prototype.insertSheet = function (name) {
  var sh = new __Sheet(name);
  __state.sheets[name] = sh;
  __state.sheetOrder.push(name);
  return sh;
};
__Spreadsheet.prototype.getId = function () { return __state.spreadsheetId; };
__Spreadsheet.prototype.getSheets = function () {
  return __state.sheetOrder.map(function (n) { return __state.sheets[n]; });
};

var SpreadsheetApp = {
  openById: function (id) { return id === __state.spreadsheetId ? __state.ss : null; }
};

var PropertiesService = {
  getScriptProperties: function () {
    return {
      getProperty: function (k) {
        return Object.prototype.hasOwnProperty.call(__state.props, k) ? __state.props[k] : null;
      },
      setProperty: function (k, v) {
        k = String(k); v = String(v);
        if (__state.setPropertyFailKey === k) {
          __state.setPropertyFailKey = null;
          throw new Error('simulated PropertiesService quota failure');
        }
        if (__state.truncatePropertyKey === k) {
          __state.truncatePropertyKey = null;
          v = v.slice(0, __state.truncatePropertyLength);
        }
        __state.props[k] = v;
        __state.propertySetLog.push(k);
        return this;
      },
      deleteProperty: function (k) { delete __state.props[String(k)]; return this; },
      getProperties: function () {
        var o = {};
        Object.keys(__state.props).forEach(function (k) { o[k] = __state.props[k]; });
        return o;
      }
    };
  }
};

function __pad2(n) { return (n < 10 ? '0' : '') + n; }
function __fmtKst(date) {
  var k = new Date(date.getTime() + 9 * 3600 * 1000);
  return k.getUTCFullYear() + '-' + __pad2(k.getUTCMonth() + 1) + '-' + __pad2(k.getUTCDate()) + ' ' +
    __pad2(k.getUTCHours()) + ':' + __pad2(k.getUTCMinutes());
}

/* ---- SHA-256 ---- */
function __rotr(x, n) { return (x >>> n) | (x << (32 - n)); }
function __utf8Bytes(str) {
  var out = [];
  for (var i = 0; i < str.length; i++) {
    var c = str.charCodeAt(i);
    if (c < 0x80) out.push(c);
    else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f));
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < str.length) {
      var c2 = str.charCodeAt(i + 1);
      if (c2 >= 0xdc00 && c2 <= 0xdfff) {
        var cp = 0x10000 + ((c - 0xd800) << 10) + (c2 - 0xdc00);
        out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
        i++;
      } else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
    } else out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
  }
  return out;
}
function __sha256Bytes(text) {
  var K = [1116352408, 1899447441, 3049323471, 3921009573, 961987163, 1508970993, 2453635748, 2870763221,
    3624381080, 310598401, 607225278, 1426881987, 1925078388, 2162078206, 2614888103, 3248222580,
    3835390401, 4022224774, 264347078, 604807628, 770255983, 1249150122, 1555081692, 1996064986,
    2554220882, 2821834349, 2952996808, 3210313671, 3336571891, 3584528711, 113926993, 338241895,
    666307205, 773529912, 1294757372, 1396182291, 1695183700, 1986661051, 2177026350, 2456956037,
    2730485921, 2820302411, 3259730800, 3345764771, 3516065817, 3600352804, 4094571909, 275423344,
    430227734, 506948616, 659060556, 883997877, 958139571, 1322822218, 1537002063, 1747873779,
    1955562222, 2024104815, 2227730452, 2361852424, 2428436474, 2756734187, 3204031479, 3329325298];
  var H = [1779033703, 3144134277, 1013904242, 2773480762, 1359893119, 2600822924, 528734635, 1541459225];
  var bytes = __utf8Bytes(String(text));
  var bitLen = bytes.length * 8;
  bytes.push(0x80);
  while (bytes.length % 64 !== 56) bytes.push(0);
  bytes.push(0, 0, 0, 0);
  bytes.push((bitLen >>> 24) & 0xff, (bitLen >>> 16) & 0xff, (bitLen >>> 8) & 0xff, bitLen & 0xff);
  var w = new Array(64);
  for (var i = 0; i < bytes.length; i += 64) {
    for (var t = 0; t < 16; t++) {
      w[t] = ((bytes[i + t * 4] << 24) | (bytes[i + t * 4 + 1] << 16) | (bytes[i + t * 4 + 2] << 8) | bytes[i + t * 4 + 3]) | 0;
    }
    for (t = 16; t < 64; t++) {
      var s0 = (__rotr(w[t - 15], 7) ^ __rotr(w[t - 15], 18) ^ (w[t - 15] >>> 3));
      var s1 = (__rotr(w[t - 2], 17) ^ __rotr(w[t - 2], 19) ^ (w[t - 2] >>> 10));
      w[t] = (w[t - 16] + s0 + w[t - 7] + s1) | 0;
    }
    var a = H[0], b = H[1], c = H[2], d = H[3], e = H[4], f = H[5], g = H[6], h = H[7];
    for (t = 0; t < 64; t++) {
      var S1 = (__rotr(e, 6) ^ __rotr(e, 11) ^ __rotr(e, 25));
      var ch = ((e & f) ^ ((~e) & g));
      var temp1 = (h + S1 + ch + K[t] + w[t]) | 0;
      var S0 = (__rotr(a, 2) ^ __rotr(a, 13) ^ __rotr(a, 22));
      var maj = ((a & b) ^ (a & c) ^ (b & c));
      var temp2 = (S0 + maj) | 0;
      h = g; g = f; f = e; e = (d + temp1) | 0; d = c; c = b; b = a; a = (temp1 + temp2) | 0;
    }
    H[0] = (H[0] + a) | 0; H[1] = (H[1] + b) | 0; H[2] = (H[2] + c) | 0; H[3] = (H[3] + d) | 0;
    H[4] = (H[4] + e) | 0; H[5] = (H[5] + f) | 0; H[6] = (H[6] + g) | 0; H[7] = (H[7] + h) | 0;
  }
  var out = [];
  for (i = 0; i < 8; i++) out.push((H[i] >>> 24) & 0xff, (H[i] >>> 16) & 0xff, (H[i] >>> 8) & 0xff, H[i] & 0xff);
  return out.map(function (v) { return v > 127 ? v - 256 : v; });
}

var Utilities = {
  Charset: { UTF_8: 'UTF-8' },
  DigestAlgorithm: { SHA_256: 'SHA_256' },
  computeDigest: function (algorithm, value) {
    if (String(algorithm) !== 'SHA_256') throw new Error('unsupported algorithm');
    return __sha256Bytes(String(value));
  },
  sleep: function (ms) { __state.sleeps.push(ms); },
  formatDate: function (date, tz, fmt) {
    if (String(tz) !== 'Asia/Seoul' || String(fmt) !== 'yyyy-MM-dd HH:mm') throw new Error('unsupported formatDate');
    return __fmtKst(date);
  },
  getUuid: function () {
    __state.uuid++;
    return '00000000-0000-4000-8000-' + ('000000000000' + __state.uuid).slice(-12);
  }
};

var LockService = {
  getScriptLock: function () {
    return {
      tryLock: function () {
        __state.lockCalls++;
        if (__state.lockAlwaysFail) return false;
        if (__state.lockHeld) return false;
        __state.lockHeld = true;
        return true;
      },
      releaseLock: function () { __state.lockHeld = false; }
    };
  }
};

var CacheService = {
  getScriptCache: function () {
    if (__state.cacheDownFactory) throw new Error('simulated CacheService outage');
    return {
      get: function (k) {
        __state.cacheCalls.push({ op: 'get', key: String(k), whileLocked: !!__state.lockHeld });
        if (__state.cacheDownGet) throw new Error('simulated CacheService get outage');
        return Object.prototype.hasOwnProperty.call(__state.cache, k) ? __state.cache[k] : null;
      },
      put: function (k, v, sec) {
        __state.cacheCalls.push({ op: 'put', key: String(k), whileLocked: !!__state.lockHeld });
        if (__state.cacheDownPut) throw new Error('simulated CacheService put outage');
        __state.cache[k] = String(v);
        __state.cacheTtl[k] = sec;
      },
      remove: function (k) { delete __state.cache[k]; delete __state.cacheTtl[k]; }
    };
  }
};

var ContentService = {
  MimeType: { JSON: 'application/json' },
  createTextOutput: function (text) {
    return {
      __text: String(text),
      mimeType: null,
      setMimeType: function (m) { this.mimeType = m; return this; },
      getContent: function () { return this.__text; }
    };
  }
};

var Logger = {
  log: function (x) { __state.logs.push(typeof x === 'string' ? x : String(x)); }
};

/* ---- 테스트 하네스 도우미 ---- */
function __reset(cfg) {
  __state = __defaultState();
  cfg = cfg || {};
  if (cfg.props) Object.keys(cfg.props).forEach(function (k) { __state.props[k] = String(cfg.props[k]); });
  if (cfg.spreadsheetId) __state.spreadsheetId = cfg.spreadsheetId;
  if (cfg.sheets) {
    Object.keys(cfg.sheets).forEach(function (name) {
      var sh = new __Sheet(name);
      sh._v = cfg.sheets[name].map(function (r) { return r.slice(); });
      __state.sheets[name] = sh;
      __state.sheetOrder.push(name);
    });
  }
  __state.ss = new __Spreadsheet();
  return true;
}

function __control(cfg) {
  cfg = cfg || {};
  Object.keys(cfg).forEach(function (k) { __state[k] = cfg[k]; });
  return true;
}

function __getState() {
  var sheets = {};
  Object.keys(__state.sheets).forEach(function (n) {
    sheets[n] = __state.sheets[n]._v.map(function (r) { return r.slice(); });
  });
  return JSON.stringify({
    props: __state.props,
    logs: __state.logs,
    sleeps: __state.sleeps,
    lockHeld: __state.lockHeld,
    lockCalls: __state.lockCalls,
    cache: __state.cache,
    cacheTtl: __state.cacheTtl,
    cacheCalls: __state.cacheCalls,
    propertySetLog: __state.propertySetLog,
    sheets: sheets
  });
}

function __callPost(payload) {
  var raw = typeof payload === 'string' ? payload : JSON.stringify(payload);
  var e = {
    parameter: {}, parameters: {}, queryString: '', pathInfo: '', contextPath: '',
    contentLength: raw.length,
    postData: { contents: raw, type: 'application/json', length: raw.length, name: 'postData' }
  };
  return doPost(e).getContent();
}

function __callGet(query) {
  var e = { parameter: query || {}, parameters: {}, queryString: '', pathInfo: '', contextPath: '', contentLength: -1 };
  return doGet(e).getContent();
}

function __tryMutate() {
  try {
    var r = mutate_(function () { return { ok: true, marker: 'mutated' }; });
    return JSON.stringify({ ok: true, result: r });
  } catch (e) {
    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e), retryable: !!(e && e.extras && e.extras.retryable) });
  }
}

function __trySaveWorkerPropMaps(listJson) {
  try {
    var list = JSON.parse(listJson);
    saveWorkerPropMaps_(list);
    return JSON.stringify({ ok: true });
  } catch (e) {
    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });
  }
}

function __trySaveWorkerPropMap(name, objJson) {
  try {
    saveWorkerPropMap_(name, JSON.parse(objJson));
    return JSON.stringify({ ok: true });
  } catch (e) {
    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });
  }
}

function __tryWorkerPropMap(name) {
  try {
    var m = workerPropMap_(name);
    return JSON.stringify({ ok: true, value: m });
  } catch (e) {
    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });
  }
}

function __tryBumpWriteBudget() {
  try {
    bumpWriteBudget_();
    return JSON.stringify({ ok: true });
  } catch (e) {
    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });
  }
}

function __workerStopActive() {
  return workerStopActive_();
}

function __configJson() {
  return JSON.stringify({ version: CONFIG.VERSION, authGuard: CONFIG.AUTH_GUARD, maxWrites: CONFIG.MAX_WRITES_PER_MINUTE, maxStateBytes: CONFIG.WORKER.MAX_STATE_PROP_BYTES });
}
