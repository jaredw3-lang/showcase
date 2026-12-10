// Load a product page in Bot Chrome (CDP on localhost:9334) and print
// {"html": ..., "images": [...]} : the page after its scripts ran, and the
// big images on it. For stores that refuse plain downloads (FootJoy: 403).
// Opens its own tab and closes it; never touches other tabs.
//   node bin/page.mjs <url>
const CDP = process.env.BOT_CHROME || 'http://localhost:9334';
//   node bin/page.mjs --image <url>   prints the image's bytes as base64
const asImage = process.argv[2] === '--image';
const url = process.argv[asImage ? 3 : 2];
if (!/^https:\/\//.test(url || '')) { console.error('https url required'); process.exit(1); }
const tab = await (await fetch(`${CDP}/json/new?${encodeURIComponent(url)}`, { method: 'PUT' })).json();
const ws = new WebSocket(tab.webSocketDebuggerUrl);
let n = 0; const waiting = {};
const send = (method, params) => new Promise(r => { const id = ++n; waiting[id] = r; ws.send(JSON.stringify({ id, method, params })); });
ws.onmessage = e => { const d = JSON.parse(e.data); if (d.id && waiting[d.id]) waiting[d.id](d.result); };
const done = async code => { try { await fetch(`${CDP}/json/close/${tab.id}`); } catch {} process.exit(code); };
setTimeout(() => done(2), 50000);
await new Promise(r => { ws.onopen = r; });
if (asImage) {
  await new Promise(r => setTimeout(r, 3000));
  const r = await send('Runtime.evaluate', { awaitPromise: true, returnByValue: true, expression:
    `fetch(location.href).then(r => r.ok ? r.blob() : Promise.reject(r.status)).then(b => new Promise(ok => {
       const f = new FileReader(); f.onload = () => ok(f.result.split(',')[1]); f.readAsDataURL(b); }))` });
  const b64 = r?.result?.value;
  if (!b64) await done(3);
  process.stdout.write(b64, () => done(0));
} else {
await new Promise(r => setTimeout(r, 8000));
await send('Runtime.evaluate', { expression: 'window.scrollTo(0, 600)' });
await new Promise(r => setTimeout(r, 1500));
const res = await send('Runtime.evaluate', {
  returnByValue: true,
  expression: `JSON.stringify({
    html: document.documentElement.outerHTML,
    images: [...new Set([...document.images]
      .filter(i => (i.naturalWidth || 0) >= 400 && (i.naturalHeight || 0) >= 300)
      .map(i => i.currentSrc || i.src).filter(s => s && !s.startsWith('data:')))]
  })`,
});
const out = res?.result?.value || '{"html":"","images":[]}';
process.stdout.write(out, () => done(0));
}
