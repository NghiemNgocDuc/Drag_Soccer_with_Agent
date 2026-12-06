import assert from 'node:assert/strict';
import test from 'node:test';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';

const source = await readFile(new URL('../../static/js/ui/page-requests.js', import.meta.url), 'utf8');
const flush = async () => { for(let i=0;i<8;i++) await Promise.resolve(); };
function fixture() {
  const window = new EventTarget(), document = new EventTarget();
  document.hidden = false;
  const navigator = {onLine:true}, timers = new Map();
  let id = 0;
  vm.runInNewContext(source, {window,document,navigator,AbortController,TypeError,
    setTimeout(fn,ms){timers.set(++id,{fn,ms});return id;},clearTimeout(i){timers.delete(i);}});
  return {poll:window.AgentSoccerRequests.poll,window,document,navigator,timers,
    tick(){const [key,timer]=timers.entries().next().value;timers.delete(key);timer.fn();}};
}

test('slow reads never overlap; next interval begins after completion', async () => {
  const f=fixture();let calls=0,done;
  const poll=f.poll(()=>{calls++;return new Promise(r=>done=r);},{intervalMs:1000});
  poll.start();poll.start();poll.run();
  assert.equal(calls,1);assert.equal(f.timers.size,0);
  done();await flush();assert.equal([...f.timers.values()][0].ms,1000);
  f.tick();assert.equal(calls,2);poll.destroy();done();await flush();
  assert.equal(f.timers.size,0);
});

test('failures back off to cap and a success restores normal cadence', async () => {
  const f=fixture();let fail=true,errors=0;
  const poll=f.poll(async()=>{if(fail)throw Error('offline');},{intervalMs:1000,maxDelayMs:4000,onError(){errors++;}});
  poll.start();await flush();assert.equal([...f.timers.values()][0].ms,2000);
  f.tick();await flush();assert.equal([...f.timers.values()][0].ms,4000);
  f.tick();await flush();assert.equal([...f.timers.values()][0].ms,4000);
  fail=false;f.tick();await flush();assert.equal([...f.timers.values()][0].ms,1000);
  assert.equal(errors,3);poll.destroy();
});

test('hidden/offline/pagehide abort reads; return resumes once; stopped polls stay stopped', async () => {
  const f=fixture();const signals=[];let done;
  const poll=f.poll(signal=>{signals.push(signal);return new Promise(r=>done=r);});
  poll.start();f.document.hidden=true;f.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(signals[0].aborted,true);done();await flush();assert.equal(f.timers.size,0);
  f.navigator.onLine=false;f.document.hidden=false;f.document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(signals.length,1);
  f.navigator.onLine=true;f.window.dispatchEvent(new Event('online'));assert.equal(signals.length,2);
  f.window.dispatchEvent(new Event('pagehide'));assert.equal(signals[1].aborted,true);done();await flush();
  f.window.dispatchEvent(new Event('pageshow'));assert.equal(signals.length,3);
  poll.stop();assert.equal(signals[2].aborted,true);done();await flush();
  f.window.dispatchEvent(new Event('online'));assert.equal(signals.length,3);
  poll.destroy();poll.start();assert.equal(signals.length,3);
});

test('late canceled completion cannot schedule extra work over the resumed read', async () => {
  const f=fixture(), endings=[];let calls=0;
  const poll=f.poll(()=>{calls++;return new Promise(r=>endings.push(r));});
  poll.start();f.document.hidden=true;f.document.dispatchEvent(new Event('visibilitychange'));
  f.document.hidden=false;f.document.dispatchEvent(new Event('visibilitychange'));
  endings[0]();await flush();assert.equal(f.timers.size,0);assert.equal(calls,2);
  endings[1]();await flush();assert.equal(f.timers.size,1);poll.destroy();
});

test('initial pageshow does not duplicate a completed initial read', async () => {
  const f=fixture();let calls=0;
  const poll=f.poll(async()=>{calls++;});poll.start();await flush();
  f.window.dispatchEvent(new Event('pageshow'));await flush();
  assert.equal(calls,1);assert.equal(f.timers.size,1);poll.destroy();
});
