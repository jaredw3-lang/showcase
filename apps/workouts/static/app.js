// Workouts — progressive enhancement. Every form works without this file.
(function () {
  function post(url, body) {
    return fetch(url, { method: "POST", body: body, headers: { "X-Requested-With": "fetch" } });
  }

  // Confirm before destructive posts (no alert() for the no-confirm case)
  document.querySelectorAll("form[data-confirm]").forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (!window.confirm(f.dataset.confirm)) e.preventDefault();
    });
  });

  // ---- rest timer
  var bar = document.querySelector(".restbar");
  var timerId = null;
  function fmt(s) { return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2); }
  function stopRest() { clearInterval(timerId); timerId = null; if (bar) bar.hidden = true; }
  function startRest(secs) {
    if (!bar) return;
    clearInterval(timerId);
    var end = Date.now() + secs * 1000, t = bar.querySelector(".rest-t");
    bar.classList.remove("done"); bar.hidden = false;
    function tick() {
      var left = Math.max(0, Math.round((end - Date.now()) / 1000));
      t.textContent = left ? fmt(left) : "Go";
      if (!left) {
        bar.classList.add("done"); clearInterval(timerId);
        if (navigator.vibrate) navigator.vibrate(300);
        setTimeout(stopRest, 4000);
      }
    }
    tick(); timerId = setInterval(tick, 500);
  }
  if (bar) bar.querySelector(".rest-stop").addEventListener("click", stopRest);

  // ---- delete a logged set
  function bindDelete(btn) {
    btn.addEventListener("click", function () {
      var chip = btn.closest(".setchip");
      post(btn.dataset.del).then(function (r) {
        if (!r.ok) return;
        var ex = chip.closest(".ex.live");
        chip.remove();
        updateCount(ex);
      });
    });
  }
  document.querySelectorAll(".setchip .x").forEach(bindDelete);

  function updateCount(ex) {
    var c = ex.querySelector(".count");
    if (!c) return;
    var total = c.textContent.split("/")[1];
    c.textContent = (ex.querySelectorAll(".setchip").length + 1) + "/" + total;
  }

  // ---- log a set without reloading
  document.querySelectorAll(".setform").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var btn = form.querySelector("button");
      btn.disabled = true;
      post(form.action, new FormData(form)).then(function (r) { return r.json(); }).then(function (d) {
        var ex = form.closest(".ex.live");
        var chip = document.createElement("span");
        chip.className = "setchip";
        chip.textContent = d.label;
        var x = document.createElement("button");
        x.type = "button"; x.className = "x"; x.textContent = "×";
        x.dataset.del = "/set/" + d.id + "/delete";
        chip.appendChild(x); bindDelete(x);
        ex.querySelector(".done-sets").appendChild(chip);
        updateCount(ex);
        startRest(parseInt(ex.dataset.rest || "60", 10));
      }).catch(function () { form.submit(); }).finally(function () { btn.disabled = false; });
    });
  });

  // ---- coach chat, streamed
  document.querySelectorAll("form.ask").forEach(function (form) {
    var thread = form.previousElementSibling;
    var box = form.querySelector("textarea");
    function bubble(cls, text) {
      var d = document.createElement("div");
      d.className = "msg " + cls; d.textContent = text || "";
      thread.appendChild(d); d.scrollIntoView({ block: "end", behavior: "smooth" });
      return d;
    }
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
      post(form.action, fd).then(function (res) {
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
                answer.textContent += ev.text;
              } else if (ev.type === "status") {
                status.textContent = ev.text;
              } else if (ev.type === "error") {
                status.textContent = "Coach error: " + ev.text;
              } else if (ev.type === "done") {
                if (ev.noai) status.textContent = "Saved as a note.";
                else if (!answer && status.textContent === "thinking…") status.remove();
                if (ev.saved) {
                  bubble("saved", ev.saved === 1 ? "1 thing saved — check review / the set list"
                                                 : ev.saved + " things saved — check review / the set list");
                  // Sets logged by the coach show up on reload; do it quietly if any were logged.
                  if (document.querySelector(".ex.live")) setTimeout(function () { location.reload(); }, 1800);
                }
              }
            });
            return pump();
          });
        }
        return pump();
      }).catch(function () { status.textContent = "Couldn't reach the coach."; })
        .finally(function () { btn.disabled = false; });
    });
  });
})();

// Import takes a while — say so instead of looking frozen.
(function () {
  var f = document.getElementById("import-form");
  if (!f) return;
  f.addEventListener("submit", function () {
    f.querySelector("button").disabled = true;
    f.querySelector(".import-wait").hidden = false;
  });
})();
