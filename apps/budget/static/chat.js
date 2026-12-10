// Budget chat, streamed. From Workouts' app.js. The form works without this file
// only as far as saving the question; answers need it.
(function () {
  document.querySelectorAll("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (!window.confirm(f.dataset.confirm)) e.preventDefault();
    });
  });

  var form = document.querySelector("form.ask");
  if (!form) return;
  var thread = document.querySelector(".thread");
  var box = form.querySelector("textarea");
  function bubble(cls, text) {
    var d = document.createElement("div");
    d.className = "msg " + cls; d.textContent = text || "";
    thread.appendChild(d); d.scrollIntoView({ block: "end", behavior: "smooth" });
    return d;
  }
  if (thread.lastElementChild) thread.lastElementChild.scrollIntoView({ block: "end" });

  document.querySelectorAll(".tryit [data-q]").forEach(function (b) {
    b.addEventListener("click", function () {
      box.value = b.dataset.q;
      b.parentNode.remove();
      form.requestSubmit();
    });
  });

  box.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) form.requestSubmit();
  });
  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var q = box.value.trim();
    if (!q) return;
    bubble("user", q);
    box.value = "";
    var btn = form.querySelector("button"); btn.disabled = true;
    var status = bubble("status", "thinking…");
    var answer = null, buf = "";
    var fd = new FormData(); fd.append("q", q);
    fetch(form.action, { method: "POST", body: fd }).then(function (res) {
      if (res.redirected || !res.body) { status.textContent = "Signed out — reload the page."; return; }
      var reader = res.body.getReader(), dec = new TextDecoder();
      function pump() {
        return reader.read().then(function (r) {
          if (r.done) return;
          buf += dec.decode(r.value, { stream: true });
          var parts = buf.split("\n\n"); buf = parts.pop();
          parts.forEach(function (p) {
            if (p.indexOf("data: ") !== 0) return;
            var ev = JSON.parse(p.slice(6));
            if (ev.type === "text") {
              if (!answer) { status.remove(); answer = bubble("assistant", ""); }
              answer.textContent += answer.textContent ? ev.text : ev.text.replace(/^\s+/, "");
            } else if (ev.type === "status") {
              if (answer) { status = bubble("status", ev.text); answer = null; }
              else status.textContent = ev.text;
            } else if (ev.type === "error") {
              if (!status.isConnected) status = bubble("status", "");
              status.textContent = "Chat error: " + ev.text;
            } else if (ev.type === "done") {
              if (ev.noai) status.textContent = "Saved, but the chat is off (no API key).";
              else if (status.isConnected && /…$/.test(status.textContent)) status.remove();
              if (ev.changed) bubble("saved", ev.changed === 1 ? "1 change saved" : ev.changed + " changes saved");
            }
          });
          return pump();
        });
      }
      return pump();
    }).catch(function () { status.textContent = "Couldn't reach the chat."; })
      .finally(function () { btn.disabled = false; });
  });
})();
