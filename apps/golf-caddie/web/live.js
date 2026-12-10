// Live sharing for the Wolf and Vegas scorekeepers.
// The scorekeeper's phone stays in charge: the game still lives in its storage,
// and each change is also pushed to the server so anyone with the link
// (/watch/<id>) can follow along. The link is kept in game.live.id.
//
//   LiveShare.init('wolf', () => game, save)  // once, on page load
//   LiveShare.changed()                       // after every save()
//   LiveShare.card()                          // the share card, for play()
//   LiveShare.stop()                          // when the game is cleared
const LiveShare = (() => {
  let kind, getGame, persist, timer = null, status = '', box = null;

  const link = id => location.origin + '/watch/' + id;
  const current = () => { const g = getGame(); return g && g.live && g.live.id ? g : null; };

  function payload(g) { const { live, ...rest } = g; return rest; }

  async function post(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                 body: JSON.stringify(body), credentials: 'same-origin' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(j.error || r.status), { status: r.status });
    return j;
  }

  // Push now; on no signal, try again shortly (the course often has none).
  async function push() {
    clearTimeout(timer); timer = null;
    const g = current(); if (!g) return;
    setStatus('Sending…');
    try {
      await post('/api/live', { kind, id: g.live.id, game: payload(g) });
      setStatus('Up to date');
    } catch (e) {
      if (e.status === 401) { setStatus('Signed out: open the caddie and sign in again'); return; }
      if (e.status === 403) { setStatus('This link belongs to someone else'); return; }
      setStatus('No signal: will retry');
      timer = setTimeout(push, 15000);
    }
  }

  function changed() {
    if (!current()) return;
    clearTimeout(timer); timer = setTimeout(push, 500);
  }

  async function start() {
    const g = getGame(); if (!g) return;
    setStatus('Starting…');
    try {
      const r = await post('/api/live', { kind, game: payload(g) });
      g.live = { id: r.id }; persist();
      setStatus('Up to date'); render();
    } catch (e) {
      setStatus(e.status === 401 ? 'Signed out: sign in again first' : e.status === 403 ? e.message : 'No signal: try again in a moment');
      render();
    }
  }

  async function stop() {
    const g = current(); if (!g) return;
    const id = g.live.id; delete g.live; persist();
    clearTimeout(timer); timer = null; status = '';
    render();
    try { await post('/api/live/stop', { id }); } catch (_) {}
  }

  // Text it: the phone's share sheet, else copy to the clipboard.
  async function send() {
    const g = current(); if (!g) return;
    const url = link(g.live.id), title = (kind === 'wolf' ? 'Wolf' : 'Vegas') + ': ' + g.players.join(', ');
    if (navigator.share) {
      try { await navigator.share({ title, text: 'Follow our game live', url }); return; } catch (_) { return; }
    }
    try { await navigator.clipboard.writeText(url); setStatus('Link copied'); } catch (_) { setStatus('Copy the link above'); }
  }

  function setStatus(s) { status = s; const st = box && box.querySelector('.live-status'); if (st) st.textContent = s; }

  function render() {
    if (!box) return;
    box.innerHTML = '';
    const g = current();
    const el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
    if (!g) {
      box.append(el('b', null, '📡 Share live'),
        el('div', 'muted', 'Send a link so friends can follow the scores and money as you play. They can watch, not change anything.'));
      const b = el('button', 'btn', 'Share a live link'); b.style.marginTop = '10px'; b.onclick = start;
      box.append(b);
      if (status) box.append(el('div', 'muted live-status', status));
      return;
    }
    const url = link(g.live.id);
    box.append(el('b', null, '📡 Sharing live'));
    // Plain text, not a link: in the Home Screen app a link would open a page
    // with no way back. Tapping it copies it instead.
    const a = el('div', 'live-link', url.replace(/^https?:\/\//, '')); a.dataset.url = url;
    a.style.cssText = 'word-break:break-all;margin:6px 0;color:#166534;user-select:all;-webkit-user-select:all';
    a.onclick = async () => { try { await navigator.clipboard.writeText(url); setStatus('Link copied'); } catch (_) {} };
    const row = el('div', 'nav');
    const s = el('button', 'btn', 'Send link'); s.onclick = send;
    const x = el('button', 'btn ghost', 'Stop sharing');
    x.onclick = () => { if (confirm('Stop sharing? The link will stop working.')) stop(); };
    row.append(s, x);
    box.append(a, row, el('div', 'muted live-status', status || 'Up to date'));
  }

  function card() {
    box = document.createElement('div'); box.className = 'card';
    render(); return box;
  }

  function init(k, get, save) {
    kind = k; getGame = get; persist = save;
    if (current()) push();   // reopening the page: catch the server up
  }

  return { init, changed, card, stop };
})();
