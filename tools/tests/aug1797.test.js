'use strict';
// AUG-1797: after Undo or Apply, tools/setup.html says "done" only when root.sh's summary says every item was done; a
// run that left items as they are shows its own summary line. The page's script in Node's vm with the fake DOM.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {documentFrom} = require('./dom');

const KEY = 'FAKE-KEY-1797';
const HTML = fs.readFileSync(path.join(__dirname, '..', 'setup.html'), 'utf8').replace('{{KEY}}', KEY);
const SCRIPT = /<script>([\s\S]*?)<\/script>/.exec(HTML)[1];

async function settle() {
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
}

/** The page, with a setup.py whose /api/root streams `output` and then @@DONE or @@FAILED. */
async function pageRunning(output) {
  const doc = documentFrom(HTML);
  const answer = (url) => {
    if (url === '/api/config') return {path: '/fake', exists: true, problems: [], sections: []};
    if (url === '/api/status') return {running: null, ok: null};
    return {};
  };
  const win = {
    document: doc, console, TextDecoder, URL,
    location: {hash: '#key=' + KEY, pathname: '/', search: ''},
    history: {replaceState() { win.location.hash = ''; }},
    sessionStorage: {getItem: () => null, setItem() {}},
    setInterval: () => 1, clearInterval() {}, setTimeout: () => 0,
    addEventListener() {}, confirm: () => true, open() {},
    async fetch(url) {
      if (url !== '/api/root') return {ok: true, status: 200, json: async () => answer(url)};
      const chunks = [new TextEncoder().encode(output)];
      return {ok: true, status: 200, body: {getReader: () => ({
        read: async () => (chunks.length ? {done: false, value: chunks.shift()} : {done: true})})}};
    }
  };
  win.window = win;
  vm.createContext(win);
  vm.runInContext(SCRIPT, win);
  await settle();
  return {doc, status: () => doc.getElementById('status').textContent};
}

const SUMMARY = '\n== Summary\nHome button: OK\nApps, preferences and stop markers: OK, 2 skipped\nStep C: OK\n\n';

test('Undo with every item done says the TV has its own values back', async () => {
  const page = await pageRunning(SUMMARY.replace(', 2 skipped', '') +
    "Done: the TV's own values are back. A restart clears anything still in memory.\n@@DONE\n");
  await page.doc.getElementById('root-restore').onclick();
  await settle();
  assert.equal(page.status(), 'The TV has its own values back.');
});

test('Undo that left items as they are shows its summary line instead', async () => {
  const line = 'Done, except 2 item(s) left as they are (SKIPPED above). A restart clears anything still in memory.';
  const page = await pageRunning(SUMMARY + line + '\n@@DONE\n');
  await page.doc.getElementById('root-restore').onclick();
  await settle();
  assert.equal(page.status(), line);
});
