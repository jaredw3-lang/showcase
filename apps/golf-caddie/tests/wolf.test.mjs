// node --test tests/   — Wolf scoring rules (web/wolf-rules.js)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const ctx = { module: { exports: {} } };
vm.runInNewContext(fs.readFileSync(new URL('../web/wolf-rules.js', import.meta.url), 'utf8'), ctx);
const W = ctx.module.exports;
const game = (holes, over = {}) => ({ players: ['A', 'B', 'C', 'D'], holes,
  settings: { ...W.WOLF_DEFAULTS, ...over } });
const pts = r => Array.from(r.points);

test('wolf rotates, last place is wolf on 17-18', () => {
  const g = game({ 1: { choice: 'lone', scores: [3, 5, 5, 5] } });   // A +4
  assert.deepEqual([1, 2, 3, 4, 5, 16].map(h => W.wolfFor(g, h)), [0, 1, 2, 3, 0, 3]);
  assert.equal(W.wolfFor(g, 17), 1);                    // B, C, D tied at 0: first of them
  assert.equal(W.wolfFor(game({}, { lastPlaceWolf: false }), 17), 0);
});

test('partner: win and loss', () => {
  let r = W.scoreHole(game({ 1: { choice: 'partner', partner: 2, scores: [4, 5, 6, 5] } }), 1, 0);
  assert.deepEqual(pts(r), [2, 0, 2, 0]);
  r = W.scoreHole(game({ 1: { choice: 'partner', partner: 2, scores: [5, 4, 6, 5] } }), 1, 0);
  assert.deepEqual(pts(r), [0, 3, 0, 3]);
});

test('lone and blind wolf', () => {
  assert.deepEqual(pts(W.scoreHole(game({ 1: { choice: 'lone', scores: [3, 4, 4, 4] } }), 1, 0)), [4, 0, 0, 0]);
  assert.deepEqual(pts(W.scoreHole(game({ 1: { choice: 'lone', scores: [5, 4, 6, 6] } }), 1, 0)), [0, 2, 2, 2]);
  assert.deepEqual(pts(W.scoreHole(game({ 1: { choice: 'blind', scores: [3, 4, 4, 4] } }), 1, 0)), [8, 0, 0, 0]);
});

test('ties wash, or carry when set', () => {
  const holes = { 1: { choice: 'lone', scores: [4, 4, 5, 5] }, 2: { choice: 'partner', partner: 2, scores: [5, 3, 5, 5] } };
  assert.deepEqual(Array.from(W.totals(game(holes))), [0, 2, 2, 0]);
  assert.deepEqual(Array.from(W.totals(game(holes, { carryTies: true }))), [0, 4, 4, 0]);
});

test('incomplete hole scores nothing; settle sums to zero', () => {
  const g = game({ 1: { choice: 'lone', scores: [3, 4, 4] }, 2: { choice: 'partner', partner: 2, scores: [5, 4, 4, 5] } });
  assert.deepEqual(Array.from(W.totals(g)), [0, 2, 2, 0]);
  const s = Array.from(W.settle(g));
  assert.deepEqual(s, [-4, 4, 4, -4]);
});

test('three players', () => {
  const g = { players: ['A', 'B', 'C'], settings: { ...W.WOLF_DEFAULTS }, holes: {
    1: { choice: 'partner', partner: 1, scores: [5, 5, 4] }, 4: { choice: 'lone', scores: [3, 4, 4] } } };
  assert.equal(W.wolfFor(g, 4), 0);
  assert.deepEqual(Array.from(W.totals(g)), [4, 0, 3]);
});
