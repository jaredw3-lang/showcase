// Shop: one section on screen at a time; swipe photos, tap color dots, sort
// items into To buy / Skipped, tell the bot. No build step.
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const BADGE = { kept: '✓ To buy', skipped: 'Skipped', bought: '✓ Bought', suggested: '' };
  const LIST = { kept: 'To buy', skipped: 'Skipped', suggested: 'For review', bought: 'Bought' };
  const tabState = ($('.tabs') || {}).dataset?.tab;

  let toastTimer;
  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2600);
  }

  const money = v => '$' + v.toLocaleString('en-US', { minimumFractionDigits: v % 1 ? 2 : 0, maximumFractionDigits: 2 });

  async function post(url, body) {
    const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok && !('ok' in data)) throw new Error(data.error || data.message || `Error ${r.status}`);
    return data;
  }

  // ---- photos and colors ----------------------------------------------------
  function visiblePhotos(card) {
    return $$('[data-photos] img', card).filter(i => !i.classList.contains('hide'));
  }

  function drawDots(card) {
    const imgs = visiblePhotos(card);
    const dots = $('[data-dots]', card);
    if (!dots) return;
    dots.innerHTML = imgs.length > 1 ? imgs.map(() => '<i></i>').join('') : '';
    markDot(card);
  }

  function markDot(card) {
    const strip = $('[data-photos]', card);
    const imgs = visiblePhotos(card);
    if (!strip || imgs.length < 2) return;
    const i = Math.round(strip.scrollLeft / strip.clientWidth);
    $$('[data-dots] i', card).forEach((d, n) => d.classList.toggle('on', n === i));
  }

  function applyColor(card, colorId) {
    card.dataset.color = colorId || '';
    const imgs = $$('[data-photos] img', card);
    const match = imgs.filter(i => i.dataset.color === String(colorId));
    imgs.forEach(i => i.classList.toggle('hide', match.length > 0 && i.dataset.color !== String(colorId) && i.dataset.color !== ''));
    const strip = $('[data-photos]', card);
    if (strip) strip.scrollLeft = 0;
    $$('.swatch', card).forEach(s => {
      const on = s.dataset.colorId === String(colorId);
      s.classList.toggle('on', on);
      s.setAttribute('aria-checked', on ? 'true' : 'false');
      if (on) {
        const name = $('[data-color-name]', card);
        if (name) name.textContent = s.dataset.name;
        // "suggested" only until he has picked a color himself
        const picked = $$('.swatch', card).some(x => x.dataset.chosen === '1');
        const sugg = $('[data-sugg]', card);
        if (sugg) sugg.hidden = s.dataset.suggested !== '1' || picked;
      }
    });
    drawDots(card);
    // the section circle shows the top option in its current color
    const sec = card.closest('.post');
    if (sec && $('.card', sec) === card) {
      const first = visiblePhotos(card)[0];
      const ring = $(`.sec[data-goto="${sec.dataset.slot}"] img`);
      if (ring && first) ring.src = first.src;
    }
    drawOutfit();
  }

  // ---- "worn together": the top option of each worn-together section --------
  function drawOutfit() {
    $$('[data-outfit-slot]').forEach(tile => {
      const sec = $(`.post[data-slot="${tile.dataset.outfitSlot}"]`);
      const card = sec && $('.card', sec);
      tile.hidden = !card;
      if (!card) return;
      const img = visiblePhotos(card)[0];
      if (img) $('[data-outfit-img]', tile).src = img.src;
      const color = $('.swatch.on', card);
      $('[data-outfit-caption]', tile).textContent = color ? color.dataset.name : $('h3', card).textContent;
    });
  }

  // ---- sections: one on screen at a time -----------------------------------
  const sections = () => $$('.post');
  const current = () => $('.post.current');

  function label(sec) {
    const cards = $$('.card', sec);
    const n = cards.length;
    const c = $('[data-count]', sec);
    if (c) c.textContent = n === 1 ? '1 option' : `${n} options`;
    cards.forEach((card, i) => {
      $('[data-option-label]', card).textContent = n > 1 ? `Option ${i + 1} of ${n}` : '';
    });
    const badge = $(`.sec[data-goto="${sec.dataset.slot}"] [data-sec-n]`);
    if (badge) { badge.textContent = n; badge.hidden = n < 2; }
  }

  function button(text, cls, onClick) {
    const b = document.createElement('button');
    b.textContent = text;
    if (cls) b.className = cls;
    b.addEventListener('click', onClick);
    return b;
  }

  function drawNav(sec) {
    const all = sections(), i = all.indexOf(sec);
    const prev = all[i - 1], next = all[i + 1];
    const [back, fwd] = $$('.arrow', sec);
    back.disabled = !prev;
    fwd.disabled = !next;
    const foot = $('[data-sec-foot]', sec);
    foot.replaceChildren();
    if (prev) foot.appendChild(button('‹ ' + prev.dataset.name, '', () => show(prev)));
    if (next) foot.appendChild(button('Next: ' + next.dataset.name + ' ›', 'next', () => show(next)));
    else {
      const d = document.createElement('div');
      d.className = 'done';
      d.textContent = 'That’s the last section';
      foot.appendChild(d);
    }
  }

  function show(sec, { scroll = true } = {}) {
    if (!sec) return;
    sections().forEach(p => p.classList.toggle('current', p === sec));
    $$('.sec').forEach(b => b.classList.toggle('on', b.dataset.goto === sec.dataset.slot));
    const chip = $(`.sec[data-goto="${sec.dataset.slot}"]`);
    if (chip) {  // center its circle in the row (scrollIntoView would also move the page)
      const row = chip.parentElement;
      row.scrollTo({ left: chip.offsetLeft - row.clientWidth / 2 + chip.clientWidth / 2, behavior: 'smooth' });
    }
    history.replaceState(null, '', '#s-' + sec.dataset.slot);
    label(sec);
    drawNav(sec);
    $$('.card', sec).forEach(drawDots);
    drawOutfit();
    if (scroll) window.scrollTo({ top: 0 });
  }

  // An item that moved to another list leaves this one; an emptied section
  // goes too, and the next one comes up.
  function leave(card) {
    const sec = card.closest('.post');
    card.classList.add('leaving');
    setTimeout(() => {
      card.hidden = true;
      card.classList.remove('card');
      if ($('.card', sec)) { label(sec); drawOutfit(); return; }
      const all = sections(), i = all.indexOf(sec);
      const go = all[i + 1] || all[i - 1];
      const chip = $(`.sec[data-goto="${sec.dataset.slot}"]`);
      if (chip) chip.hidden = true;
      $$(`[data-outfit-slot="${sec.dataset.slot}"]`).forEach(t => { t.hidden = true; t.removeAttribute('data-outfit-slot'); });
      sec.hidden = true;
      sec.classList.remove('post', 'current');
      if (go) {
        toast(`${sec.dataset.name} done. On to ${go.dataset.name}`);
        show(go);
        return;
      }
      const p = document.createElement('p');
      p.className = 'empty-list';
      p.textContent = tabState === 'suggested' ? 'Nothing left to review.' : 'Nothing here now.';
      $('.feed').appendChild(p);
    }, 260);
  }

  // ---- lists -----------------------------------------------------------------
  function setState(card, state) {
    card.dataset.state = state;
    $('[data-badge]', card).textContent = tabState === state ? '' : (BADGE[state] || '');
    $$('[data-act]', card).forEach(b => { b.hidden = !b.dataset.in.split(' ').includes(state); });
  }

  function updateBar(d) {
    $('[data-total]').textContent = d.total ? money(d.total) : '$0';
    const save = d.was_total > d.total ? ` · save ${money(d.was_total - d.total)}` : '';
    $('[data-total-sub]').textContent = `To buy: ${d.count} item${d.count === 1 ? '' : 's'}${save}`;
    Object.entries(d.counts || {}).forEach(([st, n]) => {
      const el = $(`[data-tab-count="${st}"]`);
      if (el) el.textContent = n;
    });
    const send = $('[data-send]');
    if (send) {
      send.hidden = !d.pending;
      $('[data-pending]', send).textContent = d.pending;
    }
  }

  async function act(card, action, extra) {
    try {
      const d = await post(`/api/item/${card.dataset.item}`, { action, ...extra });
      const moved = d.state !== card.dataset.state;
      setState(card, d.state);
      updateBar(d);
      if (moved && tabState && d.state !== tabState) {
        toast(`Moved to ${LIST[d.state]}`);
        leave(card);
      }
      return d;
    } catch (e) {
      toast(e.message);
    }
  }

  // ---- wire up ---------------------------------------------------------------
  $$('.card').forEach(card => {
    setState(card, card.dataset.state);
    applyColor(card, card.dataset.color);
    const strip = $('[data-photos]', card);
    if (strip) strip.addEventListener('scroll', () => markDot(card), { passive: true });
    $$('.swatch', card).forEach(s => s.addEventListener('click', () => {
      if (s.classList.contains('on')) return;
      $$('.swatch', card).forEach(x => { x.dataset.chosen = x === s ? '1' : '0'; });
      applyColor(card, s.dataset.colorId);
      act(card, 'color', { color_id: Number(s.dataset.colorId) });
    }));
    $$('[data-act]', card).forEach(b => b.addEventListener('click', async () => {
      const a = b.dataset.act;
      const d = await act(card, a);
      if (d && (a === 'more' || a === 'buy')) {
        b.classList.add('asked');
        toast(a === 'buy' ? 'Added to the bot\'s buy list. Tap "Tell the bot" when you\'re done.'
                          : 'The bot will look for alternatives. Tap "Tell the bot" when you\'re done.');
      }
    }));
  });

  document.addEventListener('click', e => {
    const go = e.target.closest('[data-goto]');
    if (go) return show($(`.post[data-slot="${go.dataset.goto}"]`));
    const step = e.target.closest('[data-step]');
    if (step) {
      const all = sections(), i = all.indexOf(current());
      show(all[i + Number(step.dataset.step)]);
    }
  });

  const send = $('[data-send]');
  if (send) send.addEventListener('click', async () => {
    send.disabled = true;
    try {
      const d = await post(`/api/hunt/${send.dataset.send}/send`);
      toast(d.message);
      if (d.ok) send.hidden = true;
    } catch (e) {
      toast(e.message);
    } finally {
      send.disabled = false;
    }
  });

  // ---- refresh: the button, and noticing when the bot changed the hunt ------
  // Keeps the list (?tab=), the section (#s-) and roughly where you were.
  function reload() {
    sessionStorage.setItem('shop-scroll', String(window.scrollY));
    const b = $('[data-reload]');
    if (b) b.classList.add('spin');
    location.reload();
  }
  const reloadBtn = $('[data-reload]');
  if (reloadBtn) reloadBtn.addEventListener('click', reload);

  const fresh = $('[data-fresh]');
  if (fresh) {
    fresh.addEventListener('click', reload);
    const check = async () => {
      if (document.hidden || !fresh.hidden) return;
      try {
        const r = await fetch(`/api/hunt/${fresh.dataset.hunt}/changed`, { cache: 'no-store' });
        const d = await r.json();
        if (d.at && d.at !== fresh.dataset.at) {
          if ('auto' in fresh.dataset) return reload();  // a new, empty search: just show the finds
          fresh.hidden = false;
        }
      } catch (e) { /* offline for a moment: try again next time */ }
    };
    setInterval(check, 10000);
    document.addEventListener('visibilitychange', check);  // coming back to the app
  }

  // ---- asking the bot ----------------------------------------------------------
  // Questions go to the bot right away; its answers (`shop reply`) are fetched
  // every few seconds and shown under the question, both on the item and in
  // the chat sheet. Text is always set with textContent, never as HTML.
  const chat = $('[data-chat]');
  if (chat) {
    const hunt = chat.dataset.hunt;
    let last = Number(chat.dataset.last) || 0;
    let waiting = new Set((chat.dataset.waiting || '').split(',').filter(Boolean).map(Number));
    const dot = $('[data-chat-dot]');

    function msgEl(m, tag) {
      const d = document.createElement('div');
      d.className = 'msg ' + m.author;
      d.dataset.msg = m.id;
      const who = document.createElement('b');
      who.textContent = m.author === 'me' ? 'You' : 'Bot';
      d.appendChild(who);
      if (tag && m.item_title) {
        const a = document.createElement('a');
        a.className = 'about';
        a.dataset.gotoItem = m.item_id;
        a.textContent = '· ' + m.item_title;
        d.appendChild(a);
      }
      const p = document.createElement('p');
      p.textContent = m.text;
      d.appendChild(p);
      return d;
    }

    function typingEl(qid) {
      const d = document.createElement('div');
      d.className = 'msg bot typing';
      d.dataset.typing = qid;
      d.innerHTML = '<b>Bot</b><p>Thinking…</p>';
      return d;
    }

    function containers(m) {
      const out = [[$('[data-msgs="all"]'), true]];
      const item = m.item_id && $(`[data-msgs="${m.item_id}"]`);
      if (item) out.push([item, false]);
      return out;
    }

    function addMsg(m) {
      if ($(`[data-msg="${m.id}"]`)) return;
      const empty = $('[data-empty]');
      if (empty) empty.hidden = true;
      containers(m).forEach(([box, tag]) => {
        const typing = m.reply_to && $(`[data-typing="${m.reply_to}"]`, box);
        const el = msgEl(m, tag);
        if (typing) typing.replaceWith(el); else box.appendChild(el);
        if (m.author === 'me' && waiting.has(m.id)) box.appendChild(typingEl(m.id));
      });
      if (m.author === 'bot' && chat.hidden) dot.hidden = false;
      last = Math.max(last, m.id);
      const all = $('[data-msgs="all"]');
      all.scrollTop = all.scrollHeight;
    }

    function drawTyping() {
      $$('[data-typing]').forEach(t => { if (!waiting.has(Number(t.dataset.typing))) t.hidden = true; });
      waiting.forEach(qid => {
        $$(`[data-msg="${qid}"]`).forEach(q => {
          const box = q.parentElement;
          if (!$(`[data-typing="${qid}"]`, box)) q.after(typingEl(qid));
        });
      });
    }
    drawTyping();

    let timer;
    async function poll() {
      clearTimeout(timer);
      try {
        if (!document.hidden) {
          const r = await fetch(`/api/hunt/${hunt}/messages?after=${last}`, { cache: 'no-store' });
          const d = await r.json();
          waiting = new Set(d.waiting);
          d.messages.forEach(addMsg);
          drawTyping();
        }
      } catch (e) { /* offline for a moment */ }
      timer = setTimeout(poll, waiting.size ? 4000 : 20000);
    }
    timer = setTimeout(poll, waiting.size ? 4000 : 20000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });

    $$('[data-ask]').forEach(form => form.addEventListener('submit', async e => {
      e.preventDefault();
      const input = form.elements.text, btn = $('button', form);
      const text = input.value.trim();
      if (!text) return;
      btn.disabled = true;
      try {
        const r = await fetch(`/api/hunt/${hunt}/ask`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, item_id: form.dataset.item ? Number(form.dataset.item) : null }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || !d.ok) throw new Error(d.message || `Error ${r.status}`);
        input.value = '';
        input.blur();
        waiting.add(d.message.id);
        addMsg({ ...d.message, item_title: form.dataset.item ? $('h3', form.closest('.card')).textContent : null });
        const send = $('[data-send]');
        if (send) send.hidden = true;  // his taps went along with the question
        poll();
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
      }
    }));

    $('[data-open-chat]').addEventListener('click', () => {
      chat.hidden = false;
      dot.hidden = true;
      const all = $('[data-msgs="all"]');
      all.scrollTop = all.scrollHeight;
    });
    $('[data-close-chat]').addEventListener('click', () => { chat.hidden = true; });
    chat.addEventListener('click', e => {
      if (e.target === chat) { chat.hidden = true; return; }
      const about = e.target.closest('[data-goto-item]');
      if (!about) return;
      const card = $(`.card[data-item="${about.dataset.gotoItem}"]`);
      if (!card) return toast('That item is in another list');
      chat.hidden = true;
      show(card.closest('.post'), { scroll: false });
      card.scrollIntoView({ behavior: 'smooth', block: 'start' });
      card.classList.add('flash');
      setTimeout(() => card.classList.remove('flash'), 1500);
    });
  }

  // ---- starting a new search (home page) -------------------------------------
  const newSearch = $('[data-new-search]');
  if (newSearch) newSearch.addEventListener('submit', async e => {
    e.preventDefault();
    const text = newSearch.elements.text.value.trim();
    if (!text) return toast('Say what you\'re looking for first.');
    const btn = $('button', newSearch);
    btn.disabled = true;
    btn.textContent = 'Sending to the bot…';
    try {
      const d = await post('/api/hunts', { text });
      if (!d.ok) throw new Error(d.message);
      location.href = d.url;
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
      btn.textContent = 'Start searching';
    }
  });

  // ---- done / reopen ----------------------------------------------------------
  $$('[data-done]').forEach(b => b.addEventListener('click', async () => {
    const done = b.dataset.done === '1';
    try {
      await post(`/api/hunt/${b.dataset.hunt}/done`, { done });
      if (done) { location.href = '/'; return; }  // see it move to Done
      location.reload();
    } catch (e) { toast(e.message); }
  }));

  // ---- start: the section in the address (#s-12), else the first ------------
  sections().forEach(label);
  const fromHash = location.hash.startsWith('#s-') && $(`.post[data-slot="${location.hash.slice(3)}"]`);
  show(fromHash || sections()[0], { scroll: false });
  const y = sessionStorage.getItem('shop-scroll');
  if (y !== null) { sessionStorage.removeItem('shop-scroll'); window.scrollTo(0, Number(y)); }
})();
