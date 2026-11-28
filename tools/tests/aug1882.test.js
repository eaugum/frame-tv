'use strict';
// AUG-1882: curtains (cover entities) on the Home Assistant tab: a tile each, ← → sets the position, OK opens or
// closes, and OK stops one that's moving.
const test = require('node:test');
const assert = require('node:assert/strict');
const {loadApp} = require('./harness');

const COVERS = ['cover.plisse:Plissé', 'cover.lamell', 'cover.gone', 'cover.simple'];

/** An app with HA connected and the curtains' states sent; covers in the order the tab shows them. */
function connected(covers) {
  const app = loadApp({config: {homeAssistant: true, homeAssistantUrl: 'http://ha.test:8123',
    homeAssistantToken: 'DUMMY-ha-token', homeAssistantCovers: covers || COVERS}});
  const sock = app.sockets[0];
  sock.readyState = 1;
  sock.onmessage({data: JSON.stringify({type: 'auth_required'})});
  sock.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  const sub = JSON.parse(sock.sent.find((s) => /subscribe_entities/.test(s)));
  sock.onmessage({data: JSON.stringify({type: 'event', id: sub.id, event: {a: {
    'cover.plisse': {s: 'open', a: {current_position: 60, supported_features: 15}, lc: 1},
    'cover.lamell': {s: 'closing', a: {current_position: 30, supported_features: 15, friendly_name: 'Lamell'}, lc: 1},
    'cover.gone': {s: 'unavailable', a: {}, lc: 1},
    'cover.simple': {s: 'closed', a: {supported_features: 3, friendly_name: 'Simple'}, lc: 1}
  }}})});
  sock.onmessage({data: JSON.stringify({type: 'result', id: sub.id, success: true, result: null})});
  app.advance(1000);   // home.js draws once the states have settled
  return {app, sock, sub: sub.id};
}

function calls(sock) {
  return sock.sent.map((s) => JSON.parse(s)).filter((m) => m.type === 'call_service');
}

/** Into the Home Assistant tab, on its first tile. */
function openTab(app) {
  app.key('back');   // from Home's tiles to the tab bar
  const bar = app.eval("FrameTV.nav.bar");
  const items = app.json("(function () { var t = document.getElementById('tabs').children, r = []; for (var i = 0; i < t.length; i++) r.push(t[i].textContent); return r; })()");
  const at = items.findIndex((t) => /Home Assistant/.test(t));
  assert.ok(at >= 0, 'the tab bar has Home Assistant: ' + items.join(' | '));
  for (let i = bar; i < at; i++) app.key('right');
  for (let i = bar; i > at; i--) app.key('left');
  app.key('down');
}

function tiles(app) {
  return app.json("(function () { var p = document.querySelectorAll('.tile'), r = []; for (var i = 0; i < p.length; i++) if (/Curtain/.test(p[i].textContent)) r.push({text: p[i].textContent, cls: p[i].className}); return r; })()");
}

test('the group has the curtains HA has, without the unavailable one', () => {
  const {app} = connected();
  const g = app.json("HA.group('covers').map(function (e) { return [e.id, e.name, HA.positions(e)]; })");
  assert.deepEqual(g, [['cover.plisse', 'Plissé', true], ['cover.lamell', 'Lamell', true], ['cover.simple', 'Simple', false]]);
});

test('a tile per curtain, with its state and position; ← → and OK move it', () => {
  const {app, sock} = connected();
  openTab(app);
  let t = tiles(app);
  assert.equal(t.length, 3, JSON.stringify(t));
  assert.match(t[0].text, /Plissé.*Open.*40% down/, 'the number and the bar say how far down');
  assert.match(t[1].text, /Lamell.*Closing….*70% down/);
  assert.match(t[2].text, /Simple.*Closed/);
  assert.doesNotMatch(t[2].text, /%/, 'no number when closed, and no position without one');

  app.key('ok');   // the dimmer on Plissé
  assert.match(tiles(app)[0].cls, /ha-dim/);
  app.key('right');
  app.key('right');   // → pulls it down
  assert.match(tiles(app)[0].text, /60% down/, 'at once on the screen');
  assert.equal(calls(sock).length, 0, 'not to HA before the presses stop');
  app.advance(300);
  assert.deepEqual(calls(sock).map((m) => [m.service, m.service_data]), [['set_cover_position', {position: 40}]]);
  app.key('ok');   // all the way closed
  app.advance(300);
  assert.deepEqual(calls(sock)[1].service_data, {position: 0});
  app.key('back');   // out of the dimmer
  assert.doesNotMatch(tiles(app)[0].cls, /ha-dim/);

  app.key('right');
  app.key('ok');   // Lamell is closing: OK stops it, without the dimmer
  assert.deepEqual(calls(sock)[2], {type: 'call_service', domain: 'cover', service: 'stop_cover',
    target: {entity_id: 'cover.lamell'}, id: calls(sock)[2].id});
  assert.doesNotMatch(tiles(app)[1].cls, /ha-dim/);
});

test('OK on a curtain without a position opens it when closed, and closes it when open', () => {
  // The harness has no layout, so → only reaches the second tile: Simple goes first.
  const {app, sock, sub} = connected(['cover.simple', 'cover.plisse']);
  openTab(app);
  app.key('ok');
  assert.deepEqual([calls(sock)[0].service, calls(sock)[0].target], ['open_cover', {entity_id: 'cover.simple'}]);
  assert.doesNotMatch(tiles(app)[0].cls, /ha-dim/, 'no dimmer without a position');
  sock.onmessage({data: JSON.stringify({type: 'event', id: sub, event: {c: {'cover.simple': {'+': {s: 'open', lc: 2}}}}})});
  app.advance(1000);
  assert.match(tiles(app)[0].text, /Simple.*Open/);
  app.key('ok');
  assert.equal(calls(sock)[1].service, 'close_cover');
});

test('the browser preview has sample curtains', () => {
  const app = loadApp({config: {homeAssistant: true}});
  assert.ok(app.eval('HA.sample()'));
  assert.equal(app.eval("HA.group('covers').length"), 3);
});

test('↓ from a lone light reaches the curtains under it, not the guest network further down', (t) => {
  // The harness has no layout: here tiles get their box from the left, top, width and height home.js gives them.
  const {Element} = require('./dom');
  const before = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = function () {
    const n = (k) => parseFloat(this.style[k]) || 0;
    const left = n('left'), top = n('top'), width = n('width'), height = n('height');
    return {left, top, right: left + width, bottom: top + height, width, height, x: left, y: top};
  };
  t.after(() => { Element.prototype.getBoundingClientRect = before; });

  const app = loadApp({config: {homeAssistant: true, homeAssistantUrl: 'http://ha.test:8123',
    homeAssistantToken: 'DUMMY-ha-token', homeAssistantLights: ['light.one'], homeAssistantCovers: COVERS.slice(0, 2),
    homeAssistantGuestWifi: ['switch.guest']}});
  const sock = app.sockets[0];
  sock.readyState = 1;
  sock.onmessage({data: JSON.stringify({type: 'auth_required'})});
  sock.onmessage({data: JSON.stringify({type: 'auth_ok'})});
  const sub = JSON.parse(sock.sent.find((s) => /subscribe_entities/.test(s)));
  sock.onmessage({data: JSON.stringify({type: 'event', id: sub.id, event: {a: {
    'light.one': {s: 'on', a: {friendly_name: 'One'}, lc: 1},
    'cover.plisse': {s: 'open', a: {current_position: 100, supported_features: 15}, lc: 1},
    'cover.lamell': {s: 'open', a: {current_position: 100, supported_features: 191}, lc: 1},
    'switch.guest': {s: 'on', a: {}, lc: 1}
  }}})});
  sock.onmessage({data: JSON.stringify({type: 'result', id: sub.id, success: true, result: null})});
  app.advance(1000);
  openTab(app);
  const focus = () => app.eval("(function () { var p = document.querySelectorAll('.tile.focus'); return p.length ? p[0].textContent : ''; })()");
  assert.match(focus(), /One/, 'starts on the light');
  app.key('down');
  assert.match(focus(), /Curtain.*Plissé/);
  app.key('right');
  assert.match(focus(), /Curtain.*lamell/i);
  app.key('down');
  assert.match(focus(), /Guest Wi-Fi/);
  app.key('up');
  assert.match(focus(), /Curtain/);
});

// AUG-1883: the slats' tilt.

test('↑ ↓ tilt the slats of a curtain that tilts; on one that doesn\'t they end the dimmer', () => {
  const {app, sock, sub} = connected(['cover.lamell', 'cover.plisse']);
  sock.onmessage({data: JSON.stringify({type: 'event', id: sub, event: {c: {'cover.lamell': {'+': {s: 'open',
    a: {current_position: 100, current_tilt_position: 50, supported_features: 191}}}}}})});
  app.advance(1000);
  openTab(app);
  assert.match(tiles(app)[0].text, /Open(Tilt 50%)$/, 'all the way up: no number, only the tilt');
  assert.doesNotMatch(tiles(app)[1].text, /Tilt/, 'Plissé has no tilt');

  app.key('ok');
  assert.match(tiles(app)[0].text, /↑ ↓ tilt/);
  app.key('up');
  app.key('up');
  assert.match(tiles(app)[0].text, /Tilt 70%/, 'at once on the screen');
  assert.match(tiles(app)[0].cls, /ha-dim/, '↑ didn\'t end the dimmer');
  app.key('right');   // the position as well, sent on its own
  assert.match(tiles(app)[0].text, /10% down · Tilt 70%/);
  app.advance(300);
  const sent = calls(sock).map((m) => [m.service, m.service_data]);
  assert.deepEqual(sent.sort(), [['set_cover_position', {position: 90}], ['set_cover_tilt_position', {tilt_position: 70}]]);
  for (let i = 0; i < 9; i++) app.key('down');
  app.advance(300);
  assert.deepEqual(calls(sock).pop().service_data, {tilt_position: 0}, 'no lower than 0');
  app.key('back');

  app.key('right');
  app.key('ok');   // Plissé: ↓ ends the dimmer, as on a light
  assert.match(tiles(app)[1].cls, /ha-dim/);
  app.key('down');
  assert.doesNotMatch(tiles(app)[1].cls, /ha-dim/);
});
