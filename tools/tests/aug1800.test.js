'use strict';
// AUG-1800: data from services is checked before it goes into CSS, app choice and deep links.
//  - T67/T80: a picture path from Stasera (or a picture address from YouTube or Spotify) can't close url() and add a
//    picture from another host; every url() in CSS is made by one function, which encodes or rejects.
//  - T69/ST20: a service's app is found by its id first, and by its whole name only for an id not known; another
//    app can't take a service by its name or hide the built-in Netflix by an id suffix.
//  - T88: Apple TV, Prime Video and YouTube ids are checked whole before they go into a deep link.
// Sample data and fake hosts only; nothing leaves the harness's fake XHR.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {loadApp, ROOT} = require('./harness');

const STASERA = 'https://stasera.test';
const LAN = '192.168.1.50';

// MARK: - What a browser fetches for a CSS value

/**
 * The addresses a browser would fetch for a background-image (or mask-image) value, as CSS Syntax 3 tokenizes it:
 * url(...) unquoted, or url("...") / url('...'). null when the value is invalid (a bad url or string token, or a
 * string left open), since the browser then drops the whole declaration.
 */
function fetches(value) {
  const s = String(value), out = [];
  let i = 0;
  const ws = (c) => c === ' ' || c === '\t' || c === '\n' || c === '\r' || c === '\f';
  const hex = (c) => /[0-9a-fA-F]/.test(c);
  function escape() {   // after a backslash: the escaped code point
    if (hex(s[i])) {
      let h = '';
      while (h.length < 6 && hex(s[i])) h += s[i++];
      if (ws(s[i])) i++;
      return String.fromCodePoint(parseInt(h, 16) || 0xFFFD);
    }
    return s[i++];
  }
  function string(q) {   // after the opening quote; null for a bad string (a raw newline)
    let v = '';
    while (i < s.length) {
      const c = s[i++];
      if (c === q) return v;
      if (c === '\n' || c === '\r' || c === '\f') return null;
      if (c === '\\') {
        if (i >= s.length) return v;
        if (s[i] === '\n' || s[i] === '\r' || s[i] === '\f') { i++; continue; }
        v += escape();
      } else v += c;
    }
    return v;   // EOF: the string ends there (a parse error, but the value is kept)
  }
  function skipBlock() {   // after '(' of another function: to its ')'
    let depth = 1;
    while (i < s.length && depth) {
      const c = s[i++];
      if (c === '(') depth++;
      else if (c === ')') depth--;
      else if (c === '"' || c === "'") { if (string(c) === null) return false; }
    }
    return true;
  }
  while (i < s.length) {
    const m = /^[A-Za-z-][\w-]*\(/.exec(s.slice(i));
    if (!m) { if (s[i] === '"' || s[i] === "'") { i++; if (string(s[i - 1]) === null) return null; } else i++; continue; }
    i += m[0].length;
    if (m[0].toLowerCase() !== 'url(') { if (!skipBlock()) return null; continue; }
    while (ws(s[i])) i++;
    if (s[i] === '"' || s[i] === "'") {   // url( <string> ): a function
      const q = s[i++], v = string(q);
      if (v === null) return null;
      while (ws(s[i])) i++;
      if (s[i] !== ')') return null;
      i++;
      out.push(v);
      continue;
    }
    let v = '';   // an unquoted url token
    for (;;) {
      if (i >= s.length) { out.push(v); break; }
      const c = s[i++];
      if (c === ')') { out.push(v); break; }
      if (ws(c)) { while (ws(s[i])) i++; if (s[i] === ')' || i >= s.length) { i++; out.push(v); break; } return null; }
      if (c === '"' || c === "'" || c === '(' || /[\x00-\x08\x0b\x0e-\x1f\x7f]/.test(c)) return null;
      if (c === '\\') { if (s[i] === '\n') return null; v += escape(); continue; }
      v += c;
    }
  }
  return out;
}

// MARK: - Recording the page's CSS

const CSS_PROPS = ['backgroundImage', 'background', 'maskImage', 'webkitMaskImage'];

/** Every picture value set on an element in the page: [{prop, value, urls}]. */
function cssValues(app) {
  const out = [];
  (function walk(n) {
    if (n.style) for (const p of CSS_PROPS) if (n.style[p]) out.push({prop: p, value: n.style[p], urls: fetches(n.style[p])});
    (n.childNodes || []).forEach(walk);
  })(app.document.documentElement);
  return out;
}

/** The addresses fetched that aren't Stasera's pictures or files in the app. */
function foreign(values) {
  const bad = [];
  for (const v of values) {
    if (v.urls === null) continue;   // dropped by the browser
    for (const u of v.urls) {
      if (u.indexOf(STASERA + '/tv/img/') === 0 && u.slice(STASERA.length).indexOf('//') < 0) continue;
      if (/^(symbols|icons)\/[\w-]+\.(png|svg)$/.test(u)) continue;
      if (/^https:\/\/i\.(ytimg|scdn)\.(com|co)\//.test(u)) continue;
      bad.push(u + '   ← ' + v.prop + ': ' + v.value);
    }
  }
  return bad;
}

// MARK: - Stasera with picture paths

function item(id, title, p, extra) {
  return Object.assign({kind: 'show', titleId: id, title, providers: ['Netflix'], networks: [],
    posterPath: p, backdropPath: p, textlessBackdropPath: null, logoPath: p, stillPath: p}, extra || {});
}

function homeWith(p) {
  return {watching: [item(1, 'Show A', p), item(2, 'Show B', p)], watchingCount: 2, wantToStart: [item(3, 'Show C', p)],
    movies: [item(4, 'Movie D', p, {kind: 'movie'})], friends: [], stats: null};
}

/** Links this TV (fake answers, a made-up token) and lets /tv/home answer with home. */
function linked(home, options) {
  const app = loadApp(Object.assign({config: {stasera: true, staseraUrl: STASERA}}, options || {}));
  app.eval("Stasera.link('Fake TV', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, {secret: 'DUMMY-PAIR', code: 'ABCD', url: STASERA + '/tv/link', expiresAt: app.clock.now() + 600000});
  app.advance(3000);
  app.request(/\/tv\/pair\/poll/).respond(200, {status: 'approved', token: 'DUMMY-TOKEN'});
  app.pending().filter((x) => /\/tv\/home/.test(x.url)).forEach((x) => x.respond(200, home));
  app.advance(0);
  return app;
}

/** Hjem drawn with these paths, then the screensaver's first picture: every CSS value set. */
function drawn(p) {
  const app = linked(homeWith(p));
  app.eval('FrameTV.showSaver()');
  app.advance(1000);
  return {app, values: cssValues(app)};
}

// Breakouts of an unquoted url(), of a quoted one, and paths that aren't a file name at all.
const ATTEMPTS = [
  '/x.jpg),url(http://' + LAN + '/relay?turn=on',
  '/x.jpg), url(http://' + LAN + '/cm?cmnd=Power%20On',
  '/x.jpg") , url("http://' + LAN + '/a',
  "/x.jpg') , url('http://" + LAN + '/a',
  '/x.jpg\\29 ,url(http://' + LAN + '/b',
  '/x.jpg\n),url(http://' + LAN + '/c',
  '/../../..//' + LAN + '/d',
  '//' + LAN + '/e.jpg',
  '/x.jpg?u=http://' + LAN,
  'http://' + LAN + '/f.jpg',
  'javascript:alert(1)',
  'data:image/svg+xml,<svg/>',
  ' /x.jpg'
];

test('T67/T80: a picture path from Stasera can\'t add a picture from another host', () => {
  for (const p of ATTEMPTS) {
    const {values} = drawn(p);
    assert.deepEqual(foreign(values), [], 'path ' + JSON.stringify(p));
    assert.ok(values.every((v) => v.value.indexOf(LAN) < 0), 'the LAN address is not in any CSS value, for ' + JSON.stringify(p));
  }
});

test('T80: Data.image takes a file name and nothing else', () => {
  const app = loadApp({config: {stasera: true, staseraUrl: STASERA + '/'}});
  const image = (p, size) => app.eval('Data.image(' + JSON.stringify(p) + ', ' + JSON.stringify(size) + ')');
  assert.equal(image('/8Y43POKjjKDGI9MH89NW0NAzzp8.jpg', 'w300'), STASERA + '/tv/img/w300/8Y43POKjjKDGI9MH89NW0NAzzp8.jpg');
  assert.equal(image('/logo_x-1.svg', 'w500'), STASERA + '/tv/img/w500/logo_x-1.svg');
  assert.equal(image('/a.png'), STASERA + '/tv/img/w1280/a.png');
  for (const p of ATTEMPTS.concat(['', '/', '/..', '/.hidden', '/a/b.jpg', '/a b.jpg', '/a%20b.jpg', '/a.jpg#x'])) {
    assert.equal(image(p, 'w300'), '', 'rejected: ' + JSON.stringify(p));
  }
  for (const v of [null, undefined, 5, ['/a.jpg'], {toString: null}]) {
    assert.equal(app.eval('Data.image(' + JSON.stringify(v === undefined ? null : v) + ", 'w300')"), '', 'rejected: ' + JSON.stringify(v));
  }
});

test('T67/T80: normal Stasera pictures still show, quoted, on Hjem and in the screensaver', () => {
  const {values} = drawn('/abc123.jpg');
  const urls = [].concat(...values.map((v) => v.urls || []));
  for (const size of ['w300', 'w1280', 'w780', 'w342', 'original']) {
    assert.ok(urls.indexOf(STASERA + '/tv/img/' + size + '/abc123.jpg') >= 0, size + ' picture shown: ' + JSON.stringify(urls));
  }
  assert.deepEqual(foreign(values), []);
  assert.ok(values.filter((v) => /url\(/.test(v.value)).every((v) => /url\("/.test(v.value)), 'every url() is quoted');
  assert.ok(urls.some((u) => /^symbols\/\w+\.png$/.test(u)), 'the symbols (masks from the app) still load');
});

// MARK: - The one function

/** home.js's cssUrl, on its own. */
function cssUrl() {
  const src = fs.readFileSync(path.join(ROOT, 'web', 'home.js'), 'utf8');
  const m = /\n  function cssUrl\(url\) \{\n[\s\S]*?\n  \}\n/.exec(src);
  assert.ok(m, 'home.js has function cssUrl(url)');
  return vm.runInNewContext('(function () {' + m[0] + 'return cssUrl; })()');
}

test('T80: every url() in web/ is made by cssUrl', () => {
  const sites = [];
  for (const f of fs.readdirSync(path.join(ROOT, 'web')).filter((f) => /\.js$/.test(f))) {
    const src = fs.readFileSync(path.join(ROOT, 'web', f), 'utf8');
    const fn = f === 'home.js' ? /\n  function cssUrl\(url\) \{\n[\s\S]*?\n  \}\n/.exec(src) : null;
    const re = /(^|[^A-Za-z])url\(/gi;
    let m;
    while ((m = re.exec(src))) {
      if (fn && m.index > fn.index && m.index < fn.index + fn[0].length) continue;
      const line = src.slice(0, m.index).split('\n').length, text = src.split('\n')[line - 1];
      if (/^\s*(\*|\/\/)/.test(text)) continue;   // a comment
      sites.push(f + ':' + line + ': ' + text.trim());
    }
  }
  assert.deepEqual(sites, [], 'url( outside cssUrl');
});

test('T80: cssUrl quotes and encodes an address, or rejects it', () => {
  const f = cssUrl();
  // Addresses it takes: exactly one picture, from the same place, with nothing that can close the value.
  const ok = [
    'https://stasera.test/tv/img/w300/a.jpg',
    'http://stasera.lan:3000/tv/img/w300/a.jpg',
    'https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg',
    'https://i.scdn.co/image/ab67616d0000b273abc',
    'symbols/sun.png',
    'icons/netflix.svg',
    'https://stasera.test/tv/img/w300/x.jpg),url(http://' + LAN + '/relay?turn=on',
    'https://stasera.test/a.jpg"),url("http://' + LAN + '/a',
    "https://stasera.test/a.jpg'),url('http://" + LAN + '/a',
    'https://stasera.test/a.jpg\\"),url(http://' + LAN + '/a',
    'https://stasera.test/a.jpg\n"),url(http://' + LAN + '/a',
    'https://stasera.test/a.jpg\r\f\t x',
    'https://stasera.test/ø æ.jpg'
  ];
  for (const u of ok) {
    const v = f(u), urls = fetches(v);
    assert.match(v, /^url\("[^"\\\s()']*"\)$/, 'quoted, nothing that ends it: ' + JSON.stringify(u) + ' → ' + v);
    assert.equal(urls.length, 1, 'one picture: ' + v);
    assert.equal(decodeURI(urls[0].replace(/%(0[0-9A-F]|1[0-9A-F]|20|22|27|28|29|5C|7F)/g, (x) => String.fromCharCode(parseInt(x.slice(1), 16)))), u,
      'the same address, encoded');
    assert.equal(urls[0].split('/')[2], u.split('/')[2], 'the same host');
  }
  // What it rejects: not a picture in the app or on the web.
  for (const u of ['', 'javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:image/png;base64,AAAA', 'file:///etc/passwd',
    '//' + LAN + '/a.jpg', '/tv/img/a.jpg', 'http:/' + LAN, 'http:\\\\' + LAN + '/a', 'https:///a', ' https://stasera.test/a.jpg',
    '../a.png', 'vbscript:x', 'about:blank', null, undefined, 5, ['https://stasera.test/a.jpg'], {}]) {
    assert.equal(f(u), '', 'rejected: ' + JSON.stringify(u));
  }
});

// MARK: - YouTube's and Spotify's pictures

test('T67: a video picture address that tries to close url() adds no other host', () => {
  for (const pic of ['https://i.ytimg.com/vi/a/hq.jpg),url(http://' + LAN + '/yt', 'https://i.ytimg.com/vi/a/hq.jpg"),url("http://' + LAN + '/yt',
    'javascript:alert(1)']) {
    const video = {id: 'abcdefghijk', title: 'Fake video', channel: 'Fake', at: Date.UTC(2026, 10, 24, 10), duration: 60, views: 1,
      thumb: pic, picture: pic};
    const app = loadApp({config: {youtube: true}, after: {'youtube.js':
      'YouTube.enabled = function () { return true; }; YouTube.sample = function () { return false; };' +
      'YouTube.saved = function () { return []; }; YouTube.videos = function () { return [' + JSON.stringify(video) + ']; };'}});
    app.advance(100);
    const values = cssValues(app);
    assert.ok(values.some((v) => v.value.indexOf('i.ytimg.com') >= 0 || pic.indexOf('javascript') === 0), 'the video is drawn');
    assert.deepEqual(foreign(values), [], 'picture ' + pic);
  }
});

// MARK: - Apps: id before name (T69, ST20)

/** A TV with these apps ([id, name]), recording what is opened and sent. */
function tvWith(list, config) {
  const opened = [];
  function Data(key, value) { this.key = key; this.value = value; }
  function Control(operation, uri, mime, category, data) { this.operation = operation; this.data = data || []; }
  const tizen = {
    application: {
      getCurrentApplication: () => ({appInfo: {id: 'FrameTVapp.FrameTV', version: '1.0.0'}, getRequestedAppControl: () => null}),
      getAppsInfo: (ok) => ok(list.map(([id, name]) => ({id, name, iconPath: '', show: true}))),
      getAppInfo: (id) => { throw new Error('not installed: ' + id); },
      launch: (id, ok) => { opened.push({how: 'launch', id}); if (ok) ok(); },
      launchAppControl: (c, id, ok) => {
        const p = c.data.filter((d) => d.key === 'PAYLOAD')[0];
        opened.push({how: 'deep link', id, payload: p ? JSON.parse(p.value[0]).values : null});
        if (ok) ok();
      }
    },
    systeminfo: {getCapability: () => '6.5', getAvailableMemory: () => 1, getTotalMemory: () => 2, getPropertyValue: (p, ok, err) => err()},
    ApplicationControl: Control,
    ApplicationControlData: Data
  };
  const app = loadApp({tizen, config: config || {}});
  app.advance(100);
  app.opened = opened;
  return app;
}

const appFor = (app, key) => app.eval('(Data.appFor(' + JSON.stringify(key) + ') || {}).id || null');
const listed = (app) => app.json('(function () { var out; TV.apps(function (l) { out = l.map(function (a) { return a.id; }); }); return out; })()');
/** The names on the Apps row's tiles on Hjem. */
const shelfRow = (app) => app.document.querySelectorAll('.app .word').map((n) => n.textContent);

const PRIME = ['org.tizen.primevideo', 'Prime Video'], MUSIC = ['KlMnOpQrSt.AmazonMusic', 'Amazon Music'];
const NETFLIX = ['org.tizen.netflix-app', 'Netflix'], STORE_NETFLIX = ['RN1MCdNq8t.Netflix', 'Netflix'];

test('T69: Prime Video is Prime Video, not Amazon Music', () => {
  const both = tvWith([MUSIC, PRIME]);
  assert.equal(appFor(both, 'prime'), 'org.tizen.primevideo');
  assert.equal(both.eval("JSON.stringify(Data.serviceFor(['Amazon Prime Video']))"), JSON.stringify({key: 'prime', name: 'Prime Video'}));
  const only = tvWith([MUSIC]);
  assert.equal(appFor(only, 'prime'), null, 'Amazon Music alone is not Prime Video');
  assert.equal(only.eval("Data.serviceFor(['Amazon Prime Video'])"), null);
  assert.ok(shelfRow(only).indexOf('Amazon Music') < 0 || shelfRow(only).length > 1, 'not in the Apps row as Prime Video');
  // The old Prime app on a 2018 TV, by its id, and Prime Video's id beats any name.
  assert.equal(appFor(tvWith([MUSIC, ['evKhCgZelL.AmazonIgnitionLauncher2', 'Amazon']]), 'prime'), 'evKhCgZelL.AmazonIgnitionLauncher2');
  assert.equal(appFor(tvWith([['AbCdEfGhIj.Prime', 'Prime Video'], PRIME]), 'prime'), 'org.tizen.primevideo');
});

test('ST20: an app named like Netflix does not get Netflix\'s titles', () => {
  for (const genuine of [NETFLIX, STORE_NETFLIX]) {
    const app = tvWith([['AbCdEfGhIj.Other', 'Login for Netflix'], ['ZyXwVuTsRq.Netflix', 'A Netflix'], genuine]);
    assert.equal(appFor(app, 'netflix'), genuine[0]);
    assert.ok(shelfRow(app).indexOf('Login for Netflix') < 0 && shelfRow(app).indexOf('A Netflix') < 0, 'not in the Apps row: ' + shelfRow(app));
    assert.ok(shelfRow(app).indexOf('Netflix') >= 0, 'Netflix is: ' + shelfRow(app));
  }
  // Same name, other id: the known id wins whichever comes first.
  assert.equal(appFor(tvWith([['AbCdEfGhIj.Fake', 'Netflix'], NETFLIX]), 'netflix'), 'org.tizen.netflix-app');
  assert.equal(appFor(tvWith([NETFLIX, ['AbCdEfGhIj.Fake', 'Netflix']]), 'netflix'), 'org.tizen.netflix-app');
});

test('ST20: an id ending in .Netflix does not hide the built-in Netflix', () => {
  for (const name of ['Netflix', 'Zed']) {
    const app = tvWith([['AbCdEfGhIj.Netflix', name], NETFLIX]);
    assert.ok(listed(app).indexOf('org.tizen.netflix-app') >= 0, 'the built-in Netflix is listed (' + name + ')');
    assert.equal(appFor(app, 'netflix'), 'org.tizen.netflix-app', name);
  }
  // The store's Netflix still takes the built-in one's place.
  const store = tvWith([STORE_NETFLIX, NETFLIX]);
  assert.deepEqual(listed(store).filter((id) => /etflix/.test(id)), ['RN1MCdNq8t.Netflix']);
  assert.equal(appFor(store, 'netflix'), 'RN1MCdNq8t.Netflix');
});

test('ST20: the name still finds an app whose id is not known, but only the whole name', () => {
  const app = tvWith([['AbCdEfGhIj.HuluTV', 'Hulu'], ['KlMnOpQrSt.Paramount', 'Paramount+'], ['QwErTyUiOp.Max2', 'HBO Max'],
    ['AsDfGhJkLz.Nrk', 'NRK TV'], ['ZxCvBnMaSd.Tv2', 'TV 2 Play'], ['PoIuYtReWq.Vg', 'VG TV'], ['MnBvCxZaSd.Fake', 'Disney+ Login']]);
  assert.equal(appFor(app, 'hulu'), 'AbCdEfGhIj.HuluTV');
  assert.equal(appFor(app, 'paramount'), 'KlMnOpQrSt.Paramount');
  assert.equal(appFor(app, 'max'), 'QwErTyUiOp.Max2');
  assert.equal(appFor(app, 'nrk'), 'AsDfGhJkLz.Nrk');
  assert.equal(appFor(app, 'tv2'), 'ZxCvBnMaSd.Tv2');
  assert.equal(appFor(app, 'vgtv'), 'PoIuYtReWq.Vg');
  assert.equal(appFor(app, 'disney'), null, '"Disney+ Login" is not Disney+');
  assert.equal(appFor(app, 'nope'), null);
  assert.equal(appFor(app, 'hasOwnProperty'), null);
});

test('T69: a Prime title opens in Prime Video, with its id', () => {
  const GTI = 'amzn1.dv.gti.0eb3e5e8-1a2b-4c3d-9e8f-0123456789ab';
  const app = tvWith([MUSIC, PRIME]);
  app.eval('TV.deepLink(Data.appFor("prime").id, "prime", ' + JSON.stringify({title: 'Fake', kind: 'movie', streamingIds: {primeVideo: GTI}}) + ', function () {})');
  assert.deepEqual(app.opened, [{how: 'deep link', id: 'org.tizen.primevideo', payload: GTI}]);
});

test('the browser preview: the sample apps are found as before', () => {
  const app = loadApp({});
  app.advance(100);
  const keys = ['appletv', 'tv2', 'viaplay', 'netflix', 'max', 'disney', 'nrk', 'prime', 'vgtv'];
  assert.deepEqual(keys.map((k) => appFor(app, k)), ['com.samsung.tv.aria-video', 'PyZfkXAf88.tv2sumoTizen', 'niYSnzL6h1.Viaplay',
    'org.tizen.netflix-app', '5b8c3eb16b.BeamCTVDev', 'MCmYXNxgcu.DisneyPlus', 'n8N84lD1cR.NRKTVBeta', 'org.tizen.primevideo',
    'vGtV7app01.VGTV']);
  assert.deepEqual(shelfRow(app).slice(0, 5), ['Apple TV', 'TV 2 Play', 'Viaplay', 'Netflix', 'YouTube'], 'the Apps row on Hjem');
});

// MARK: - Deep links (T88)

const IDS = {prime: 'org.tizen.primevideo', appletv: 'com.samsung.tv.aria-video', youtube: '9Ur5IzDKqV.TizenYouTube'};

function deepLink(service, ids, extra) {
  const app = tvWith([PRIME, ['com.samsung.tv.aria-video', 'Apple TV'], ['9Ur5IzDKqV.TizenYouTube', 'YouTube']]);
  const item = Object.assign({title: 'Fake', kind: 'movie', streamingIds: ids}, extra || {});
  app.eval('TV.deepLink(' + JSON.stringify(IDS[service]) + ', ' + JSON.stringify(service) + ', ' + JSON.stringify(item) + ', function () {})');
  return app.opened;
}

test('T88: an Apple TV, Prime Video or YouTube id that is not whole only opens the app', () => {
  const GTI = 'amzn1.dv.gti.0eb3e5e8-1a2b-4c3d-9e8f-0123456789ab';
  const bad = [
    ['appletv', {appleTv: '../movie/umc.cmc.x?y=z'}], ['appletv', {appleTv: 'umc.cmc.abc#frag'}], ['appletv', {appleTv: 'umc.cmc.abc/../../x'}],
    ['appletv', {appleTv: 'umc.cmc.abc?x=1'}], ['appletv', {appleTv: ['umc.cmc.abc']}], ['appletv', {appleTv: {a: 1}}], ['appletv', {appleTv: 5}],
    ['appletv', {appleTv: 'umc.cmc.'}], ['appletv', {appleTv: 'UMC.CMC.ABC'}], ['appletv', {appleTv: 'umc.cmc.abc\n'}],
    ['prime', {primeVideo: 'amzn1.dv.gti.x'}], ['prime', {primeVideo: GTI + '?x=1'}], ['prime', {primeVideo: GTI + '\n'}],
    ['prime', {primeVideo: [GTI]}], ['prime', {primeVideo: 'xamzn1.dv.gti.' + GTI.slice(13)}], ['prime', {primeVideo: 'B0123456789ABCDEFGHIJKLMNO'}],
    ['prime', 'amzn1.dv.gti.0eb3e5e8'], ['prime', null]
  ];
  for (const [service, ids] of bad) {
    const opened = deepLink(service, ids);
    assert.deepEqual(opened.map((o) => o.how), ['launch'], service + ' ' + JSON.stringify(ids) + ': ' + JSON.stringify(opened));
  }
  for (const videoId of [['abcdefghijk'], 'abcdefghijk&x=1', 'abcdefghij', {}]) {
    const opened = deepLink('youtube', {}, {videoId});
    assert.deepEqual(opened.map((o) => o.how), ['launch'], 'youtube ' + JSON.stringify(videoId));
  }
});

test('T88: whole ids still open the title', () => {
  const GTI = 'amzn1.dv.gti.0eb3e5e8-1a2b-4c3d-9e8f-0123456789ab';
  assert.deepEqual(deepLink('prime', {primeVideo: GTI}), [{how: 'deep link', id: 'org.tizen.primevideo', payload: GTI}]);
  assert.deepEqual(deepLink('appletv', {appleTv: 'umc.cmc.4ufsmtq8fnz1cr6ajaxyk4ejb'}),
    [{how: 'deep link', id: 'com.samsung.tv.aria-video', payload: 'https://tv.apple.com/movie/umc.cmc.4ufsmtq8fnz1cr6ajaxyk4ejb'}]);
  assert.deepEqual(deepLink('appletv', {appleTv: 'umc.cmc.4ufsmtq8fnz1cr6ajaxyk4ejb'}, {kind: 'show'})[0].payload,
    'https://tv.apple.com/show/umc.cmc.4ufsmtq8fnz1cr6ajaxyk4ejb');
  assert.deepEqual(deepLink('youtube', {}, {videoId: 'dQw4w9WgXcQ'}), [{how: 'deep link', id: '9Ur5IzDKqV.TizenYouTube', payload: 'v=dQw4w9WgXcQ'}]);
});

// MARK: - After the attack (R3, R4)

test('R3: apps= in config.properties: a service named there is found by its id first, not by part of a name', () => {
  const cases = [
    ['spotify', ['AAAAAAAAAA.Fake', 'A Spotify Login'], ['rJeHak5zRg.Spotify', 'Spotify']],
    ['jellyfin', ['AAAAAAAAAA.Fake', 'A Jellyfin'], ['AprZAARz4r.Jellyfin', 'Jellyfin']],
    ['hulu', ['AAAAAAAAAA.Fake', 'A Hulu Login'], ['BbBbBbBbBb.Hulu', 'Hulu']],
    ['globoplay', ['AAAAAAAAAA.Fake', 'A Globoplay'], ['org.tizen.globoplayapp', 'Globoplay']]
  ];
  for (const [name, fake, real] of cases) {
    const app = tvWith([fake, real], {apps: [name]});
    assert.deepEqual(shelfRow(app).slice(0, 1), [real[1]], 'apps=' + name + ': ' + JSON.stringify(shelfRow(app)));
    const alone = tvWith([fake], {apps: [name]});
    assert.ok(shelfRow(alone).indexOf(fake[1]) < 0 || shelfRow(alone).length > 1, 'apps=' + name + ' with only the look-alike: not it');
  }
  // A name that is no service still finds an app by part of its name or its whole id, as before.
  assert.deepEqual(shelfRow(tvWith([['MoOnLiGhT1.Moonlight', 'Moonlight Game Streaming']], {apps: ['moonlight']})).slice(0, 1), ['Moonlight Game Streaming']);
  assert.deepEqual(shelfRow(tvWith([['MoOnLiGhT1.Moonlight', 'Moonlight']], {apps: ['moonlight1.moonlight']})).slice(0, 1), ['Moonlight']);
});

test('R4: a provider named like one of Object\'s own does not break the title\'s service', () => {
  const app = loadApp({});
  app.advance(100);
  for (const name of ['constructor', '__proto__', 'toString', 'hasOwnProperty', 'valueOf']) {
    assert.equal(app.eval('Stasera.service(' + JSON.stringify({providers: [name], networks: [name]}) + ')'), null, name);
    assert.equal(app.eval('JSON.stringify(Stasera.service(' + JSON.stringify({providers: [name, 'Netflix']}) + '))'),
      JSON.stringify({key: 'netflix', name: 'Netflix'}), name + ', then Netflix');
  }
  assert.equal(app.eval('Stasera.service({providers: ["VGTV"]}).key'), 'vgtv', 'the aliases still work');
});
