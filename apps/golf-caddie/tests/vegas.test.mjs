// node --test tests/   — Vegas scoring rules (web/vegas-rules.js)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const ctx = { module: { exports: {} } };
vm.runInNewContext(fs.readFileSync(new URL('../web/vegas-rules.js', import.meta.url), 'utf8'), ctx);
const V = ctx.module.exports;
const game = (holes, over = {}) => ({ players: ['A', 'B', 'C', 'D'], holes,
  settings: { ...V.VEGAS_DEFAULTS, ...over } });
const one = (scores, par = 4, over) => V.scoreHole(game({ 1: { par, scores } }, over), 1);

test('team numbers', () => {
  assert.equal(V.teamNumber(5, 4, false), 45);
  assert.equal(V.teamNumber(3, 10, false), 103);
  assert.equal(V.teamNumber(4, 8, true), 84);
  assert.equal(V.teamNumber(10, 3, true), 310);
  assert.equal(V.teamNumber(4, 4, true), 44);
});

test('lower number wins the difference', () => {
  const r = one([4, 5, 5, 6]);          // 45 v 56
  assert.deepEqual(Array.from(r.points), [11, 11, -11, -11]);
});

test('birdie flips the other team, both birdies cancel', () => {
  let r = one([3, 5, 4, 8]);            // 35 v 48 -> 84
  assert.deepEqual(Array.from(r.nums), [35, 84]);
  assert.equal(r.points[0], 49);
  r = one([3, 5, 3, 8]);                // both birdie: 35 v 38
  assert.deepEqual(Array.from(r.nums), [35, 38]);
  r = one([3, 5, 4, 8], 4, { flip: false });
  assert.deepEqual(Array.from(r.nums), [35, 48]);
});

test('birdie double, eagle triple', () => {
  assert.equal(one([3, 5, 4, 4], 4, { birdieDouble: true, flip: false }).points[0], (44 - 35) * 2);
  assert.equal(one([3, 5, 4, 5], 5, { birdieDouble: true, flip: false }).points[0], (45 - 35) * 3);
});

test('push, incomplete holes, rotation, money', () => {
  assert.deepEqual(Array.from(one([4, 5, 5, 4]).points), [0, 0, 0, 0]);
  assert.equal(one([4, 5, 5]), null);
  assert.equal(JSON.stringify(V.teamsFor(game({}, { rotate: true }), 7)), JSON.stringify([[0, 2], [1, 3]]));
  assert.equal(JSON.stringify(V.teamsFor(game({}, { rotate: true }), 13)), JSON.stringify([[0, 3], [1, 2]]));
  const g = game({ 1: { par: 4, scores: [4, 5, 5, 6] }, 7: { par: 4, scores: [5, 5, 4, 6] } }, { rotate: true });
  // hole 7: A&C (54->45) v B&D (56): A,C +11
  assert.deepEqual(Array.from(V.run(g).totals), [22, 0, 0, -22]);
  assert.deepEqual(Array.from(V.settle(g)), [2.2, 0, 0, -2.2]);
});
