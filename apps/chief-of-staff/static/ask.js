// Sam's Tell Claude box (templates/_ask_box.html, assistant.py).
//
// She types, sees "Working on it…", then Claude's answer in the box. When
// something changed, the page reloads so the calendar or list shows it, and
// the conversation and scroll position are put back after the reload, so
// she can reply to a question ("Which shower?") in the same exchange.
(function () {
  if (window.__askBox) return;
  window.__askBox = true;
  var KEY = "ask-chat", SCROLL = "ask-scroll", FRESH_MS = 30 * 60 * 1000;

  function load() {
    try {
      var saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
      if (saved && Date.now() - saved.at < FRESH_MS) return saved;
    } catch (e) {}
    return {chat_id: null, lines: [], at: Date.now()};
  }
  function save(state) {
    state.at = Date.now();
    try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (e) {}
  }
  function draw(box, state) {
    var thread = box.querySelector(".ask-thread");
    thread.innerHTML = "";
    state.lines.slice(-6).forEach(function (l) {
      var p = document.createElement("p");
      p.className = "ask-line " + l.who;
      p.textContent = l.text;
      thread.appendChild(p);
    });
  }

  function setup(box) {
    var state = load(), text = box.querySelector("textarea"),
        button = box.querySelector("button"), status = box.querySelector(".ask-status");
    draw(box, state);
    try {
      var y = sessionStorage.getItem(SCROLL);
      if (y !== null) {
        sessionStorage.removeItem(SCROLL);
        window.scrollTo(0, parseInt(y, 10) || 0);
      }
    } catch (e) {}

    function send() {
      var words = text.value.trim();
      if (!words || button.disabled) return;
      button.disabled = true;
      status.textContent = "Working on it…";
      state.lines.push({who: "me", text: words});
      draw(box, state);
      text.value = "";
      fetch(box.dataset.url, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({text: words, context: box.dataset.context, chat_id: state.chat_id})
      }).then(function (r) { return r.json(); }).then(function (out) {
        state.chat_id = out.chat_id || state.chat_id;
        state.lines.push({who: "claude", text: out.reply});
        save(state);
        if (out.changed) {
          status.textContent = "Done. Updating the page…";
          try { sessionStorage.setItem(SCROLL, String(window.scrollY)); } catch (e) {}
          setTimeout(function () { location.reload(); }, 900);
        } else {
          draw(box, state);
          status.textContent = "";
          button.disabled = false;
          text.focus();
        }
      }).catch(function () {
        state.lines.push({who: "claude", text: "Couldn't reach the app. Nothing was changed; try again."});
        draw(box, state);
        status.textContent = "";
        button.disabled = false;
      });
    }
    button.addEventListener("click", send);
    text.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
    });
  }
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".ask-box").forEach(setup);
  });
})();
