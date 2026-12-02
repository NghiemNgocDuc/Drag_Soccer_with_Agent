import assert from 'node:assert/strict';
import test from 'node:test';
import {createPitch2D} from '../../static/js/game/pitch-2d.js';

test('soccer audience is cached through kicks and goals, then rendering returns to idle', t => {
  const pending = new Map(), fans = [];
  let nextId = 1, now = 0;
  const noop = () => {};
  const context = new Proxy({
    createLinearGradient: () => ({addColorStop: noop}),
    createRadialGradient: () => ({addColorStop: noop}),
    arc: (x, y, r) => { if (r === 2.1 && (y < 0 || y > 875)) fans.push([x, y]); },
  }, {get: (target, key) => target[key] ?? noop});
  const rect = {left: 0, top: 0, right: 1000, bottom: 660, width: 1000, height: 660};
  const globals = {
    document: {hidden: false, getElementById: () => null, addEventListener: noop, removeEventListener: noop,
      createElement: () => ({width: 300, height: 150, style: {}, getContext: () => context,
        setAttribute: noop, remove: noop, getBoundingClientRect: () => rect})},
    window: {devicePixelRatio: 1, innerWidth: 2000, innerHeight: 2000, addEventListener: noop, removeEventListener: noop},
    ResizeObserver: class {observe() {} disconnect() {}}, localStorage: {getItem: () => null},
    requestAnimationFrame: cb => {const id = nextId++; pending.set(id, cb); return id;},
    cancelAnimationFrame: id => pending.delete(id), performance: {now: () => now},
    reportError: error => {throw error;},
  };
  const originals = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, {value, configurable: true, writable: true});
  let pitch;
  t.after(() => {
    pitch?.dispose();
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key];
    }
  });
  const flush = time => {now = time; const batch = [...pending.values()]; pending.clear(); batch.forEach(cb => cb(time));};
  pitch = createPitch2D({getBoundingClientRect: () => rect, append: noop});
  flush(0);
  const builds = pitch.snapshot().backgroundBuilds, painted = fans.length;
  assert.equal(painted, builds * 1008);
  assert.equal(new Set(fans.map(point => point.join(','))).size, 1008);
  assert.equal(pending.size, 0);
  pitch.setBall(730, 437.5); flush(16);
  pitch.celebrate(); flush(32); flush(2000);
  assert.equal(fans.length, painted, 'Kicks/goals must reuse the audience bitmap');
  assert.equal(pitch.snapshot().backgroundBuilds, builds);
  assert.equal(pitch.snapshot().effects.particles, 0);
  assert.equal(pending.size, 0, 'Audience must not keep an idle animation loop alive');
  pitch.setTheme({team_a_color: '#2459d3'}); flush(2016);
  assert.equal(fans.length, painted + 1008);
  assert.equal(pitch.snapshot().backgroundBuilds, builds + 1);
  assert.equal(pending.size, 0);
});
