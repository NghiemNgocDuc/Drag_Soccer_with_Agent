import assert from 'node:assert/strict';
import test from 'node:test';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../static/js/ui/page-requests.js', import.meta.url), 'utf8');
function fixture(fetch) {
  const window = {};
  vm.runInNewContext(source, {window, fetch, AbortController, setTimeout, clearTimeout, TypeError});
  return window.AgentSoccerRequests.json;
}
test('page requests decode successful JSON and preserve mutation payloads', async () => {
  const json = fixture(async (url, options) => {
    assert.equal(url, '/save'); assert.equal(options.body, '{"x":1}');
    assert.equal(options.method, 'POST'); assert.ok(options.signal);
    return {ok: true, json: async () => ({ok: true})};
  });
  assert.equal((await json('/save', {method: 'POST', body: '{"x":1}'})).ok, true);
});
test('HTTP and application failures never become successes', async () => {
  for (const [ok, data] of [[false, {error:'Denied'}], [true, {ok:false}], [true, {error:'Invalid'}], [true, null]]) {
    const json = fixture(async () => ({ok, status: 403, json: async () => data}));
    await assert.rejects(json('/save'));
  }
});
test('malformed responses produce a useful error', async () => {
  const json = fixture(async () => ({ok: true, json: async () => {throw new SyntaxError();}}));
  await assert.rejects(json('/save'), /unreadable response/);
});
test('timeouts cover response body parsing, abort once, and never retry writes', async () => {
  let calls = 0, aborted = 0;
  const json = fixture(async (_, options) => {
    calls++; options.signal.addEventListener('abort', () => aborted++);
    return {ok: true, json: () => new Promise(() => {})};
  });
  await assert.rejects(json('/save', {method:'POST', timeoutMs:10}), /timed out/);
  assert.equal(calls, 1); assert.equal(aborted, 1);
});
test('external cancellation reaches fetch', async () => {
  const controller = new AbortController();
  const json = fixture((_, options) => new Promise((resolve, reject) => {
    options.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
  }));
  const pending = json('/read', {signal:controller.signal});
  controller.abort();
  await assert.rejects(pending, {name:'AbortError'});
});

test('cancellation also settles a hung decoder and pre-canceled reads never fetch', async () => {
  let calls = 0;
  const json = fixture(async () => { calls++; return {ok:true,json:()=>new Promise(()=>{})}; });
  const controller = new AbortController();
  const pending = json('/read', {signal:controller.signal});
  controller.abort();
  await assert.rejects(pending, {name:'AbortError'});
  await assert.rejects(json('/read', {signal:controller.signal}), {name:'AbortError'});
  assert.equal(calls, 1);
});
test('network failures explain retry and are not automatically replayed', async () => {
  let calls = 0;
  const json = fixture(async () => {calls++; throw new TypeError('Failed to fetch');});
  await assert.rejects(json('/save', {method:'POST'}), /Connection failed/);
  assert.equal(calls, 1);
});
