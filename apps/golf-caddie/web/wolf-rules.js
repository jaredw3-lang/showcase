// Wolf scoring, kept apart from the page so it can be tested (tests/wolf.test.js).
// Points follow the common Golf News Net rules; every value is a game setting.

const WOLF_DEFAULTS = {
  teamWin: 2,        // Wolf + partner win: each of them gets this
  teamLose: 3,       // they lose: each opponent gets this
  loneWin: 4,        // Lone Wolf beats everyone
  loneLose: 2,       // Lone Wolf loses: each opponent gets this
  blindMult: 2,      // Blind Wolf: Lone Wolf points times this
  carryTies: false,  // a tied hole carries its points to the next hole (else a wash)
  lastPlaceWolf: true, // 4 players: last place in points is the Wolf on 17 and 18
  perPoint: 1,       // dollars per point when settling up
};

// Who is the Wolf on hole h (1-based)? Rotates through the order. With four
// players that's four turns each through 16; 17 and 18 go to whoever is last.
function wolfFor(game, h) {
  const n = game.players.length;
  if (game.settings.lastPlaceWolf && n === 4 && h >= 17) {
    const pts = totals(game, h - 1);
    let low = 0;
    pts.forEach((p, i) => { if (p < pts[low]) low = i; });
    return low;
  }
  return (h - 1) % n;
}

// Points every player earns on hole h. Returns {points, outcome, carryOut}, where
// outcome is null until the hole has a choice and every score.
// hole = {choice: 'partner'|'lone'|'blind', partner: index, scores: [..]}
function scoreHole(game, h, carryIn) {
  const s = game.settings, n = game.players.length;
  const hole = game.holes[h] || {};
  const zero = new Array(n).fill(0);
  const scores = hole.scores || [];
  const ready = hole.choice && (hole.choice !== 'partner' || hole.partner != null) &&
    game.players.every((_, i) => Number.isFinite(scores[i]) && scores[i] > 0);
  if (!ready) return { points: zero, outcome: null, carryOut: carryIn };

  const wolf = wolfFor(game, h);
  const wolfSide = hole.choice === 'partner' ? [wolf, hole.partner] : [wolf];
  const others = game.players.map((_, i) => i).filter(i => !wolfSide.includes(i));
  const best = side => Math.min(...side.map(i => scores[i]));
  const a = best(wolfSide), b = best(others);
  if (a === b) {
    return { points: zero, outcome: 'tie', carryOut: s.carryTies ? carryIn + 1 : 0 };
  }

  const mult = (hole.choice === 'blind' ? s.blindMult : 1) * (1 + carryIn);
  const points = zero.slice();
  let outcome;
  if (a < b) {
    outcome = 'wolf';
    const each = hole.choice === 'partner' ? s.teamWin : s.loneWin;
    wolfSide.forEach(i => { points[i] = each * mult; });
  } else {
    outcome = 'pack';
    const each = hole.choice === 'partner' ? s.teamLose : s.loneLose;
    others.forEach(i => { points[i] = each * mult; });
  }
  return { points, outcome, carryOut: 0 };
}

// Running totals through hole `through` (default 18), plus each hole's result.
function run(game, through = 18) {
  const n = game.players.length;
  const tot = new Array(n).fill(0), holes = {};
  let carry = 0;
  for (let h = 1; h <= through; h++) {
    const r = scoreHole(game, h, carry);
    holes[h] = { ...r, carryIn: carry };
    carry = r.carryOut;
    r.points.forEach((p, i) => { tot[i] += p; });
  }
  return { totals: tot, holes, carry };
}

function totals(game, through) { return run(game, through).totals; }

// Settling up: every pair pays the difference in points, so each player's net
// is (n * mine - everyone's total) * $ per point. Nets add to zero.
function settle(game) {
  const t = totals(game), n = t.length, sum = t.reduce((x, y) => x + y, 0);
  return t.map(p => (n * p - sum) * game.settings.perPoint);
}

if (typeof module !== 'undefined') {
  module.exports = { WOLF_DEFAULTS, wolfFor, scoreHole, run, totals, settle };
}
