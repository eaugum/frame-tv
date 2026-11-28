'use strict';
// AUG-1799: ordinary bugs without a security breach.
//  T72/T71  GitHub and Vercel are asked side by side, and a failed Vercel call isn't a fresh answer.
//  T73      HA gets no command before auth_ok.
//  T75      the hidden toast doesn't take the pointer.
//  T77      an expired code is replaced, not left as "Getting a code…".
//  T78      Back during "Checking…" saves nothing.
//  T81      the entity picker asks again after a failed answer.
//  T84      Stasera's answers are tied to the code or token they were asked with.
//  T86      unlinking says that Stasera must be told too.
// Every service is a fake of the harness (XHR, WebSocket); every token is made up.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {loadApp, ROOT} = require('./harness');

const MIN = 60000;
const STASERA = 'https://stasera.test';
const HA_URL = 'http://ha.test:8123';
const GH_CFG = {github: true, githubToken: 'DUMMY-github-token'};
const VC_CFG = {vercel: true, vercelToken: 'DUMMY-vercel-token'};
const DEPLOY = (state, name) => ({deployments: [{name: name || 'demo-app', state, target: 'production', created: Date.UTC(2026, 10, 24, 10)}]});

function ghRepos(app) { return app.requests.filter((r) => /api\.github\.com\/user\/repos/.test(r.url)).length; }
function vercel(app) { return app.requests.filter((r) => /api\.vercel\.com/.test(r.url)).length; }

// MARK: - T72, T71: GitHub and Vercel

test('T72: a GitHub error still asks Vercel, and the deploys that came are shown', () => {
  const app = loadApp({config: Object.assign({}, GH_CFG, VC_CFG), xhr: [
    {url: /api\.github\.com/, status: 500, body: {}},
    {url: /api\.vercel\.com/, body: DEPLOY('ERROR')}]});
  app.advance(1000);
  assert.ok(ghRepos(app) > 0, 'GitHub was asked');
  assert.equal(vercel(app), 1, 'Vercel was asked although GitHub said 500');
  const s = app.json('GitHub.summary()');
  assert.equal(s.deploys.length, 1, 'the deploy is listed');
  assert.equal(s.failed, 1, 'and the tile can say that it failed');
});

test('T72: a first start with a bad GitHub token and a good Vercel token still gets the deploys', () => {
  const app = loadApp({config: Object.assign({}, GH_CFG, VC_CFG), xhr: [
    {url: /api\.github\.com/, status: 401, body: {}},
    {url: /api\.vercel\.com/, body: DEPLOY('READY')}]});
  app.advance(1000);
  assert.equal(app.json('GitHub.summary().deploys.length'), 1);
  assert.equal(app.json('GitHub.summary().problem'), 'token', 'GitHub still says its token is refused');
});

test('T71: Vercel alone: a failed call is not an answer, and is asked again after 5 minutes', () => {
  const app = loadApp({config: VC_CFG, xhr: [{url: /api\.vercel\.com/, status: 0, error: 'network'}]});
  app.advance(1000);
  assert.equal(vercel(app), 1);
  assert.equal(app.json('GitHub.summary().loaded'), false, 'nothing was read, so nothing is "No deploys yet."');
  assert.equal(app.json('GitHub.summary().at'), 0, 'no new time');
  assert.equal(JSON.parse(app.storage.getItem('fmtv.github') || '{"data":{"at":0}}').data.at, 0, 'and none saved');
  app.xhr({url: /api\.vercel\.com/, body: DEPLOY('READY')});
  app.advance(6 * MIN);
  assert.equal(vercel(app), 2, 'asked again within the 5 minutes, not after 30');
  assert.equal(app.json('GitHub.summary().loaded'), true);
  assert.equal(app.json('GitHub.summary().deploys.length'), 1);
});

test('T71: Vercel alone: a failure keeps the earlier deploys and retries in 5 minutes', () => {
  const app = loadApp({config: VC_CFG, xhr: [{url: /api\.vercel\.com/, body: DEPLOY('READY')}]});
  app.advance(1000);
  assert.equal(app.json('GitHub.summary().deploys.length'), 1);
  app.xhr({url: /api\.vercel\.com/, status: 500, body: {}});
  app.advance(31 * MIN);
  const n = vercel(app);
  assert.ok(n >= 2, 'asked after the half hour');
  assert.equal(app.json('GitHub.summary().deploys.length'), 1, 'the old deploys stay');
  app.xhr({url: /api\.vercel\.com/, body: DEPLOY('ERROR')});
  app.advance(6 * MIN);
  assert.ok(vercel(app) > n, 'asked again within 5 minutes of the failure');
  assert.equal(app.json('GitHub.summary().failed'), 1);
});

test('T71: both modules: a failed Vercel call alone is retried after 5 minutes, and the old deploys stay', () => {
  const app = loadApp({config: Object.assign({}, GH_CFG, VC_CFG), xhr: [
    {url: /api\.github\.com\/user\/repos/, body: []},
    {url: /api\.vercel\.com/, status: 503, body: {}}]});
  app.advance(1000);
  assert.equal(vercel(app), 1);
  assert.equal(app.json('GitHub.summary().deploys.length'), 0, 'no deploys, and not claimed as "ready"');
  app.xhr({url: /api\.vercel\.com/, body: DEPLOY('READY')});
  app.advance(6 * MIN);
  assert.equal(vercel(app), 2, 'asked again after 5 minutes');
  assert.equal(app.json('GitHub.summary().deploys.length'), 1);
});

// MARK: - T73: HA

/** A fake Home Assistant: it answers auth_invalid when the first message isn't auth, as the real one does. */
function fakeHA(app, sock) {
  let first = true;
  const real = sock.send;
  sock.send = function (data) {
    real.call(sock, data);
    if (first) {
      first = false;
      if (JSON.parse(data).type !== 'auth') setTimeout0(() => sock.onmessage({data: JSON.stringify({type: 'auth_invalid', message: 'Auth message incorrectly formatted'})}));
    }
  };
  function setTimeout0(fn) { app.clock.setTimeout(fn, 0); }
}

const HA_CFG = {homeAssistant: true, homeAssistantUrl: HA_URL, homeAssistantToken: 'DUMMY-ha-token', homeAssistantLights: ['light.kitchen']};

test('T73: nothing but auth goes to HA before auth_ok, and the module stays up', () => {
  const app = loadApp({config: HA_CFG});
  const sock = app.sockets[0];
  fakeHA(app, sock);
  sock.readyState = 1;   // open, no auth_required yet
  // A key press (OK on a light) and the TV coming back to the app, in that window.
  let answered = null;
  app.eval("HA.run('light.kitchen', function (ok) { window.runOk = ok; })");
  app.setHidden(true);
  app.setHidden(false);
  app.advance(10);
  assert.equal(sock.sent.length, 0, 'nothing sent before HA asked for auth: ' + sock.sent.join(' '));
  assert.equal(app.eval('window.runOk'), false, 'the command was refused, not queued');
  sock.onmessage({data: JSON.stringify({type: 'auth_required'})});
  assert.equal(JSON.parse(sock.sent[0]).type, 'auth', 'the first message is the auth one');
  app.setHidden(true);
  app.setHidden(false);
  app.advance(10);
  assert.equal(sock.sent.length, 1, 'still only auth, until auth_ok');
  assert.notEqual(app.eval('HA.status()'), 'auth', 'the token was not called invalid');
  sock.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  app.eval("HA.run('light.kitchen')");
  assert.ok(sock.sent.some((s) => /call_service/.test(s)), 'after auth_ok commands go');
});

test('T73: a connection that drops needs auth_ok again before commands', () => {
  const app = loadApp({config: HA_CFG});
  const a = app.sockets[0];
  a.readyState = 1;
  a.onmessage({data: JSON.stringify({type: 'auth_required'})});
  a.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  a.readyState = 3;
  a.onclose({code: 1006});
  app.advance(60000);
  const b = app.sockets[app.sockets.length - 1];
  assert.notEqual(b, a, 'it reconnected');
  b.readyState = 1;
  const before = b.sent.length;
  app.eval("HA.run('light.kitchen')");
  assert.equal(b.sent.length, before, 'no command on the new socket before its auth_ok');
});

// MARK: - T75: the toast

test('T75: the toast never takes the pointer from the tabs', () => {
  const css = fs.readFileSync(path.join(ROOT, 'web', 'home.css'), 'utf8');
  const rules = css.match(/(^|\n)#toast\s*\{[^}]*\}/g) || [];
  assert.ok(rules.length >= 1, 'there is a #toast rule');
  assert.ok(/pointer-events:\s*none/.test(rules[0]), '#toast has pointer-events: none (hidden or shown)');
  assert.ok(!/#toast\.on[^}]*pointer-events:\s*auto/.test(css), 'and the shown one gives it back to nobody');
});

// MARK: - Driving the sheets

function clickText(root, selector, text) {
  const node = root.querySelectorAll(selector).filter((n) => n.textContent.indexOf(text) === 0)[0];
  if (!node) throw new Error('no ' + selector + ' starting with ' + JSON.stringify(text) + ' in ' + JSON.stringify(root.querySelectorAll(selector).map((n) => n.textContent)));
  node.click();
}

function settingsRows(app) { return app.document.getElementById('settings').querySelectorAll('.row').map((r) => r.textContent); }

function openConnections(app) {
  app.document.getElementById('tabs').children[0].click();   // the gear
  clickText(app.document.getElementById('settings'), '.row', 'Connections');
}

/** To the keyboard of a setting; the text typed, Done not yet pressed. */
function openKeyboard(app, service, setting, text) {
  const d = app.document, sheet = d.getElementById('settings');
  openConnections(app);
  clickText(sheet, '.row', service);
  clickText(sheet, '.row', setting);
  clickText(sheet, '.row', /Token|Key/.test(setting) ? 'Type a new one' : 'Change');
  for (let i = 0; i < 60; i++) app.key(8);
  for (const ch of text) app.dispatch(d, 'keypress', {charCode: ch.charCodeAt(0)});
}

function done(app) { clickText(app.document.getElementById('typer'), '.s-key', 'Done'); }

// MARK: - T78: Back during "Checking…"

test('T78: Back while a token is checked saves nothing, and the sheet does not restart the app later', () => {
  const app = loadApp({config: Object.assign({}, GH_CFG)});
  openKeyboard(app, 'GitHub', 'Token', 'DUMMY-new-token');
  done(app);
  const check = app.request(/api\.github\.com\/user$/);
  assert.equal(check.requestHeaders.Authorization, 'Bearer DUMMY-new-token');
  app.key('back');   // out of the keyboard
  check.respond(200, {login: 'dummy'});
  app.advance(10);
  assert.equal(app.eval("Settings.get('githubToken')"), 'DUMMY-github-token', 'the old token is still the one in use');
  assert.equal(JSON.stringify(app.storage.dump()).indexOf('DUMMY-new-token'), -1, 'the new one was never stored');
  for (let i = 0; i < 8; i++) app.key('back');
  app.advance(1000);
  assert.equal(app.location.reloads, 0, 'no restart for something that was cancelled');
});

test('T78: OK on Done and waiting still saves', () => {
  const app = loadApp({config: Object.assign({}, GH_CFG)});
  openKeyboard(app, 'GitHub', 'Token', 'DUMMY-new-token');
  done(app);
  app.request(/api\.github\.com\/user$/).respond(200, {login: 'dummy'});
  app.advance(10);
  assert.equal(app.eval("Settings.get('githubToken')"), 'DUMMY-new-token');
});

test('T78: Back while a city is searched does not open the list of cities afterwards', () => {
  const app = loadApp({});
  const d = app.document, sheet = d.getElementById('settings');
  d.getElementById('tabs').children[0].click();
  clickText(sheet, '.row', 'Place');
  clickText(sheet, '.row', 'Find a city');
  for (const ch of 'Oslo') app.dispatch(d, 'keypress', {charCode: ch.charCodeAt(0)});
  done(app);
  const search = app.request(/geocoding-api\.open-meteo\.com/);
  app.key('back');
  search.respond(200, {results: [{name: 'Oslo', admin1: 'Oslo', country_code: 'NO', latitude: 59.9, longitude: 10.7}]});
  app.advance(10);
  assert.ok(!settingsRows(app).some((t) => /Oslo, NO/.test(t)), 'the city list is not on the sheet: ' + settingsRows(app).join(' | '));
});

// MARK: - T81: the entity picker

test('T81: the picker asks again when it is opened after a failed answer, and does not render inside itself', () => {
  const app = loadApp({config: HA_CFG});
  const sock = app.sockets[0];   // never opened: HA is down
  openConnections(app);
  const sheet = app.document.getElementById('settings');
  clickText(sheet, '.row', 'Home Assistant');
  clickText(sheet, '.row', 'Lights');
  app.advance(10);
  assert.ok(settingsRows(app).some((t) => /Couldn't reach Home Assistant/.test(t)), 'down: says so: ' + settingsRows(app).join(' | '));
  assert.equal(sheet.querySelectorAll('.hint').length, 1, 'one hint line, no nested drawing');
  // HA comes back.
  sock.readyState = 1;
  sock.onmessage({data: JSON.stringify({type: 'auth_required'})});
  sock.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  app.advance(10);
  app.key('back');   // the page
  clickText(sheet, '.row', 'Lights');
  const req = sock.sent.map((s) => JSON.parse(s)).filter((m) => m.type === 'get_states')[0];
  assert.ok(req, 'asked HA for its entities again');
  sock.onmessage({data: JSON.stringify({id: req.id, type: 'result', success: true,
    result: [{entity_id: 'light.kitchen', attributes: {friendly_name: 'Kitchen'}}]})});
  app.advance(10);
  assert.ok(settingsRows(app).some((t) => /Kitchen/.test(t)), 'the entity is listed: ' + settingsRows(app).join(' | '));
});

test('T81: HA online but get_states failing: the picker is not asked again on every state event', () => {
  const app = loadApp({config: HA_CFG});
  const sock = app.sockets[0], msgs = () => sock.sent.map((m) => JSON.parse(m));
  sock.readyState = 1;
  sock.onmessage({data: JSON.stringify({type: 'auth_required'})});
  sock.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  const sub = msgs().filter((m) => m.type === 'subscribe_entities')[0];
  sock.onmessage({data: JSON.stringify({id: sub.id, type: 'result', success: true})});
  assert.equal(app.eval('HA.status()'), 'online');
  openConnections(app);
  const sheet = app.document.getElementById('settings');
  clickText(sheet, '.row', 'Home Assistant');
  clickText(sheet, '.row', 'Lights');
  const asks = () => msgs().filter((m) => m.type === 'get_states');
  let answered = null;
  assert.equal(asks().length, 1);
  sock.onmessage({data: JSON.stringify({id: asks()[0].id, type: 'result', success: false, error: {message: 'no'}})});
  answered = asks()[0].id;
  app.advance(10);
  for (let i = 0; i < 20; i++) {
    sock.onmessage({data: JSON.stringify({id: sub.id, type: 'event', event: {a: {['sensor.s' + i]: {s: '1', a: {}}}}})});
    app.advance(300);
    const last = asks()[asks().length - 1];
    if (last.id !== answered) { answered = last.id; sock.onmessage({data: JSON.stringify({id: last.id, type: 'result', success: false})}); }
  }
  assert.equal(asks().length, 1, 'asked once, not on every event: ' + asks().length);
  assert.ok(settingsRows(app).some((t) => /Couldn't reach Home Assistant/.test(t)));
});

// MARK: - Stasera

const ST_CFG = {stasera: true, staseraUrl: STASERA};
const PAIRING = (code) => ({secret: 'DUMMY-secret-' + code, code: code, url: STASERA + '/tv?c=' + code, expiresAt: Date.now() + 600000});

function stasera(opts) {
  return loadApp(Object.assign({config: ST_CFG}, opts || {}));
}

function pairedWith(app, code, token) {
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, Object.assign(PAIRING(code), {expiresAt: app.clock.now() + 600000}));
  app.advance(3000);
  app.request(/\/tv\/pair\/poll/).respond(200, {status: 'approved', token: token});
}

test('T84: an answer for a cancelled code does not touch the new one', () => {
  const app = stasera();
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('AAAA'));
  app.advance(3000);
  const oldPoll = app.request(/\/tv\/pair\/poll/);   // in flight for AAAA
  app.eval('Stasera.cancel()');
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('BBBB'));
  assert.equal(app.eval('Stasera.pairing().code'), 'BBBB');
  oldPoll.respond(200, {status: 'approved', token: 'DUMMY-token-for-AAAA'});
  assert.equal(app.eval('Stasera.linked()'), false, 'the cancelled code did not link the TV');
  assert.equal(app.eval('Stasera.pairing().code'), 'BBBB', 'the new code is still the one waiting');
});

test('T84: an expired old code (410) does not remove the new one, and "pending" starts no second loop', () => {
  const app = stasera();
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('AAAA'));
  app.advance(3000);
  const a = app.request(/\/tv\/pair\/poll/);
  app.eval('Stasera.cancel()');
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('BBBB'));
  a.respond(410, {});
  assert.equal(app.eval('Stasera.pairing().code'), 'BBBB', 'a 410 for AAAA leaves BBBB');
  app.advance(3000);
  const b = app.request(/\/tv\/pair\/poll/);
  const polls = () => app.requests.filter((r) => /\/tv\/pair\/poll/.test(r.url)).length;
  const before = polls();
  b.respond(200, {status: 'pending'});
  app.advance(12000);
  assert.ok(polls() - before <= 4, 'one loop (3 s apart), not two: ' + (polls() - before));
});

test('T84: "pending" for an old code starts no polling', () => {
  const app = stasera();
  app.eval("Stasera.link('The Frame', function () {})");
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('AAAA'));
  app.advance(3000);
  const a = app.request(/\/tv\/pair\/poll/);
  app.eval('Stasera.cancel()');
  a.respond(200, {status: 'pending'});
  const before = app.requests.length;
  app.advance(20000);
  assert.equal(app.requests.length, before, 'nothing more is asked');
});

test('T84: a code that was asked for and then cancelled does not show up behind the closed sheet', () => {
  const app = stasera();
  app.eval("Stasera.link('The Frame', function () { window.called = true; })");
  const start = app.request(/\/tv\/pair\/start/);
  app.eval('Stasera.cancel()');
  start.respond(200, PAIRING('AAAA'));
  assert.equal(app.eval('Stasera.pairing()'), null, 'no pairing');
  const before = app.requests.length;
  app.advance(20000);
  assert.equal(app.requests.length, before, 'and no polling');
});

test('T84: /tv/home for a token that was unlinked is not written back, and the new link asks for itself', () => {
  const app = stasera();
  pairedWith(app, 'AAAA', 'DUMMY-token-A');
  const old = app.request(/\/tv\/home/);
  assert.equal(old.requestHeaders.Authorization, 'Bearer DUMMY-token-A');
  app.eval('Stasera.unlink()');
  old.respond(200, {watching: [{title: 'The Previous Show'}]});
  assert.equal(app.json('Stasera.home().watching.length'), 0, 'nothing of the old account in memory');
  assert.equal(app.storage.getItem('fmtv.stasera.home2'), null, 'nothing in localStorage');
  pairedWith(app, 'BBBB', 'DUMMY-token-B');
  const fresh = app.request(/\/tv\/home/);
  assert.equal(fresh.requestHeaders.Authorization, 'Bearer DUMMY-token-B', 'the new account asks at once');
  assert.equal(app.json('Stasera.home().watching.length'), 0, 'and the old account is not drawn meanwhile');
});

test('T84: a late 401 for an old token does not drop a new link', () => {
  const app = stasera();
  pairedWith(app, 'AAAA', 'DUMMY-token-A');
  const old = app.request(/\/tv\/home/);
  app.eval('Stasera.unlink()');
  pairedWith(app, 'BBBB', 'DUMMY-token-B');
  old.respond(401, {});
  assert.equal(app.eval('Stasera.linked()'), true, 'still linked with B');
  assert.equal(app.eval('Stasera.token()'), 'DUMMY-token-B');
});

test('T84: a 401 for the current token still unlinks', () => {
  const app = stasera();
  pairedWith(app, 'AAAA', 'DUMMY-token-A');
  app.request(/\/tv\/home/).respond(401, {});
  assert.equal(app.eval('Stasera.linked()'), false);
});

test('T84: a search answer for an unlinked token is not an answer', () => {
  const app = stasera();
  pairedWith(app, 'AAAA', 'DUMMY-token-A');
  app.eval("Stasera.search('qqq', function (err, list) { window.got = list.map(function (t) { return t.title; }); })");
  const req = app.request(/\/tv\/search/);
  app.eval('Stasera.unlink()');
  req.respond(200, {results: [{title: 'QQQ Show'}]});
  assert.ok(app.json('window.got').indexOf('QQQ Show') < 0, 'the answer for the old token is not used');
});

// MARK: - T77, T86: the link sheet

function openStaseraSheet(app) {
  openConnections(app);
  const sheet = app.document.getElementById('settings');
  clickText(sheet, '.row', 'Stasera');
  clickText(sheet, '.row', 'Link');
}

const linkText = (app) => app.document.getElementById('link').textContent;

test('T77: an expired code is replaced at once, and "Getting a code…" always has a request behind it', () => {
  const app = stasera();
  openStaseraSheet(app);
  assert.ok(/Getting a code/.test(linkText(app)));
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('AAAA'));
  assert.ok(/AAAA/.test(linkText(app)));
  app.advance(3000);
  app.request(/\/tv\/pair\/poll/).respond(410, {});
  app.advance(10);
  if (/Getting a code/.test(linkText(app))) {
    assert.ok(app.pending().some((r) => /\/tv\/pair\/start/.test(r.url)), '"Getting a code…" with nothing being asked for');
  }
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('CCCC'));
  assert.ok(/CCCC/.test(linkText(app)), 'the new code is on the sheet');
  assert.ok(!/Getting a code/.test(linkText(app)));
});

test('T77: when asking for the new code fails, the sheet says so and offers Try again (no loop)', () => {
  const app = stasera();
  openStaseraSheet(app);
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('AAAA'));
  app.advance(3000);
  app.request(/\/tv\/pair\/poll/).respond(410, {});
  app.request(/\/tv\/pair\/start/).respond(0, null);
  assert.ok(/Couldn't reach Stasera/.test(linkText(app)));
  assert.ok(/Try again/.test(linkText(app)));
  const before = app.requests.length;
  app.advance(20000);
  assert.equal(app.requests.length, before, 'it does not hammer the server');
});

test('T77: a sheet that closes while a code is asked for does not leave the next one stuck', () => {
  const app = stasera();
  openStaseraSheet(app);
  const start = app.request(/\/tv\/pair\/start/);
  for (let i = 0; i < 4; i++) app.key('back');
  start.respond(200, PAIRING('AAAA'));   // dropped: cancelled
  openStaseraSheet(app);
  assert.ok(app.pending().some((r) => /\/tv\/pair\/start/.test(r.url)), 'the reopened sheet asks for a code');
  app.request(/\/tv\/pair\/start/).respond(200, PAIRING('BBBB'));
  assert.ok(/BBBB/.test(linkText(app)));
});

test('T86: Unlink says that the TV is only forgotten here, and asks nothing of Stasera', () => {
  const app = stasera();
  pairedWith(app, 'AAAA', 'DUMMY-token-A');
  app.request(/\/tv\/home/).respond(200, {watching: []});
  openStaseraSheet(app);
  const before = app.requests.length;
  clickText(app.document.getElementById('link'), '.row', 'Unlink');
  assert.equal(app.document.getElementById('toast').textContent, 'Unlinked on this TV. Remove it under Connections in Stasera too.');
  assert.equal(app.eval('Stasera.linked()'), false);
  assert.deepEqual(app.requests.slice(before).map((r) => r.method + ' ' + r.url), [], 'no call to Stasera or anyone');
});
