// Vegas scoring, kept apart from the page so it can be tested (tests/vegas.test.mjs).
// Rules per GOLF.com / Golf Monthly; every option is a game setting.

const VEGAS_DEFAULTS = {
  flip: true,          // a birdie flips the other team's number (if they have no birdie)
  birdieDouble: false, // winning team's birdie doubles the hole, eagle triples
  rotate: false,       // switch partners every 6 holes
  perPoint: 0.1,       // dollars per point (points add up fast)
};

// Teams on hole h as two pairs of player indexes (players 0..3).
function teamsFor(game, h) {
  if (!game.settings.rotate || h <= 6) return [[0, 1], [2, 3]];
  if (h <= 12) return [[0, 2], [1, 3]];
  return [[0, 3], [1, 2]];
}

// Two scores make one number: low digit first (4,5 -> 45), but a 10+ goes
// first (10,3 -> 103). A flip reverses the order, always making it bigger.
function teamNumber(a, b, flipped) {
  const lo = Math.min(a, b), hi = Math.max(a, b);
  let first = lo, second = hi;
  if (hi >= 10) { first = hi; second = lo; }
  if (flipped) [first, second] = [second, first];
  return Number(String(first) + String(second));
}

// Result of hole h: {nums, flipped, mult, points} where points is per player
// (winners +diff, losers -diff), or null until all four scores are in.
// hole = {par: 3|4|5, scores: [4 numbers]}
function scoreHole(game, h) {
  const s = game.settings, hole = game.holes[h] || {};
  const scores = hole.scores || [], par = hole.par || 4;
  if (![0, 1, 2, 3].every(i => Number.isFinite(scores[i]) && scores[i] > 0)) return null;

  const teams = teamsFor(game, h);
  const best = teams.map(t => Math.min(...t.map(i => scores[i])));
  const birdie = best.map(b => b <= par - 1);
  // a team's number flips when the OTHER team birdied and they didn't
  const flipped = [s.flip && birdie[1] && !birdie[0], s.flip && birdie[0] && !birdie[1]];
  const nums = teams.map((t, k) => teamNumber(scores[t[0]], scores[t[1]], flipped[k]));

  const points = [0, 0, 0, 0];
  let mult = 1;
  if (nums[0] !== nums[1]) {
    const win = nums[0] < nums[1] ? 0 : 1, lose = 1 - win;
    if (s.birdieDouble) {
      const under = par - best[win];
      mult = under >= 2 ? 3 : under === 1 ? 2 : 1;
    }
    const diff = (nums[lose] - nums[win]) * mult;
    teams[win].forEach(i => { points[i] = diff; });
    teams[lose].forEach(i => { points[i] = -diff; });
  }
  return { teams, nums, flipped, mult, points };
}

// Each player's running points (they add to zero) and hole-by-hole results.
function run(game) {
  const totals = [0, 0, 0, 0], holes = {};
  for (let h = 1; h <= 18; h++) {
    holes[h] = scoreHole(game, h);
    if (holes[h]) holes[h].points.forEach((p, i) => { totals[i] += p; });
  }
  return { totals, holes };
}

// Money: each player wins or loses their points at $ per point.
function settle(game) {
  return run(game).totals.map(p => Math.round(p * game.settings.perPoint * 100) / 100);
}

if (typeof module !== 'undefined') {
  module.exports = { VEGAS_DEFAULTS, teamsFor, teamNumber, scoreHole, run, settle };
}
