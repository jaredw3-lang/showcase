/* Cook mode: photo capture and checklist state.
   No framework, no build step — this is the only JS in the app. */

(function () {
  "use strict";

  // Long edge for dish photos. Cookbook pages want more (text needs the pixels)
  // and get their own path in the capture flow; 1568 is plenty for a pan.
  var MAX_EDGE = 1568;
  var JPEG_QUALITY = 0.85;

  /* ---------------------------------------------------------- photo upload */

  // Resizing on a canvas re-encodes the image, which drops EXIF — including the
  // GPS tag your phone stamps on a photo taken in your kitchen. That's a
  // convenient side effect, not a guarantee: the server validates independently.
  // Trust the extension as well as the type: iOS occasionally hands over a file
  // with an empty `type` when it comes from Files rather than Photos.
  function isPdf(file) {
    return file.type === "application/pdf" || /\.pdf$/i.test(file.name || "");
  }

  function shrink(file, maxEdge) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        var scale = Math.min(1, (maxEdge || MAX_EDGE) / Math.max(img.width, img.height));
        var w = Math.round(img.width * scale);
        var h = Math.round(img.height * scale);
        var canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        canvas.getContext("2d").drawImage(img, 0, 0, w, h);
        canvas.toBlob(function (blob) {
          blob ? resolve({ blob: blob, width: w, height: h })
               : reject(new Error("Could not process that image."));
        }, "image/jpeg", JPEG_QUALITY);
      };
      img.onerror = function () {
        URL.revokeObjectURL(url);
        reject(new Error("Could not read that image."));
      };
      img.src = url;
    });
  }

  document.querySelectorAll(".photo-form").forEach(function (form) {
    var input = form.querySelector('input[type=file]');
    var status = form.querySelector(".upload-status");
    var button = form.querySelector(".photo-btn");
    // Two behaviours: a dedicated photo button uploads the moment you pick one,
    // while the ask box holds the photo so you can type a question with it.
    var autoSubmit = form.hasAttribute("data-autosubmit");
    if (!input) return;

    function say(msg) { if (status) status.textContent = msg; }

    input.addEventListener("change", function () {
      var file = input.files && input.files[0];
      if (!file) return;

      if (button) button.classList.add("busy");
      say("Processing…");

      shrink(file).then(function (out) {
        var w = form.querySelector('[name=width]');
        var h = form.querySelector('[name=height]');
        if (w) w.value = out.width;
        if (h) h.value = out.height;

        if (!autoSubmit) {
          // Swap the resized image back into the input so a normal form submit
          // carries the small version, and wait for the user to hit Send.
          var shrunk = new File([out.blob], "photo.jpg", { type: "image/jpeg" });
          var dt = new DataTransfer();
          dt.items.add(shrunk);
          input.files = dt.files;
          if (button) button.classList.remove("busy");
          button.classList.add("attached");
          say("Photo attached — add a question, or just send.");
          return null;
        }

        var data = new FormData();
        data.append("photo", out.blob, "photo.jpg");
        data.append("width", out.width);
        data.append("height", out.height);
        var kind = form.querySelector('[name=kind]');
        if (kind) data.append("kind", kind.value);
        say("Uploading…");
        return fetch(form.action, { method: "POST", body: data });
      }).then(function (res) {
        if (res === null) return;                       // held for the ask form
        if (!res.ok) throw new Error("Upload failed (" + res.status + ").");
        window.location.reload();
      }).catch(function (err) {
        // Fall back to a plain submit — better a big upload than none at all.
        if (button) button.classList.remove("busy");
        say(err.message + " Sending the original instead…");
        if (autoSubmit) form.submit();
      });
    });

    // Sending shows progress: an answer takes a few seconds and a dead button
    // invites a second tap.
    form.addEventListener("submit", function () {
      var send = form.querySelector('button[type=submit]');
      if (send) { send.disabled = true; send.textContent = "Thinking…"; }
    });
  });

  /* -------------------------------------------- cookbook page capture */

  // Pages get more resolution than dish photos — printed ingredient quantities
  // are small, and a misread "5g" for "50g" is the failure that matters here.
  var PAGE_EDGE = 2576;

  document.querySelectorAll(".pages-form").forEach(function (form) {
    var input = form.querySelector('input[type=file]');
    var previews = form.querySelector(".page-previews");
    var status = form.querySelector(".upload-status");
    var go = form.querySelector(".go");
    if (!input) return;

    input.addEventListener("change", function () {
      var files = Array.prototype.slice.call(input.files || []);
      if (!files.length) return;

      previews.innerHTML = "";
      status.textContent = "Preparing " + files.length + " page" + (files.length > 1 ? "s" : "") + "…";

      // A PDF passes through untouched: it can't be drawn on a canvas, and
      // trying sends it down the error path with a message about images.
      // The cost of not shrinking is that it uploads at full size — hence the
      // tighter server-side cap on PDFs specifically.
      Promise.all(files.map(function (f) {
        return isPdf(f) ? { pdf: f } : shrink(f, PAGE_EDGE);
      }))
        .then(function (outs) {
          var dt = new DataTransfer();
          outs.forEach(function (out, i) {
            if (out.pdf) {
              dt.items.add(out.pdf);
              var tag = document.createElement("p");
              tag.className = "hint";
              tag.textContent = "📄 " + out.pdf.name;
              previews.appendChild(tag);
              return;
            }
            dt.items.add(new File([out.blob], "page" + (i + 1) + ".jpg", { type: "image/jpeg" }));
            var img = document.createElement("img");
            img.src = URL.createObjectURL(out.blob);
            previews.appendChild(img);
          });
          input.files = dt.files;
          status.textContent = outs.length > 1
            ? outs.length + " pages, read in this order. Reselect to change them."
            : "Ready. Reselect to retake.";
          go.style.display = "";
          go.textContent = "Read the recipe" + (outs.length > 1 ? " (" + outs.length + " pages)" : "");
        })
        .catch(function (err) {
          status.textContent = err.message + " Sending the originals instead…";
          go.style.display = "";
        });
    });

    form.addEventListener("submit", function () {
      if (go) { go.disabled = true; go.textContent = "Reading the page…"; }
      status.textContent = "This takes a few seconds — hold on.";
    });
  });

  /* ------------------------------------------ library: shopping selection */

  // The ticks have to outlive the page. Searching, switching a tab, starring a
  // recipe and opening one to check it are all full page loads, and each one used
  // to wipe a half-built list — so you could only shop for recipes that happened
  // to match one search. The selection lives in sessionStorage instead: it follows
  // you around the library, and is gone the next time you open the app, because a
  // list you started days ago is not one you want to submit by accident.
  var PICK_KEY = "shoppicks";

  var shopform = document.getElementById("shopform");
  var shopbar = document.getElementById("shopbar");
  if (shopform && shopbar) {
    var picks = shopform.querySelectorAll(".pick input[type=checkbox]");
    var count = shopbar.querySelector(".n");

    // The carried-over-picks container and the "elsewhere" note come from
    // library.html, but this file must not DEPEND on them being there. A deploy
    // updates the files and restarts the app; if the restart is the part that
    // doesn't happen, Flask keeps serving the template it compiled at boot
    // (Jinja caches templates when debug is off) while handing out THIS file
    // fresh from disk on every request. New script, old markup — and a hard
    // dependency would throw on the first tick and take the whole selection down
    // with it, which looks exactly like the fix never shipped. So build what's
    // missing and work either way.
    var carried = document.getElementById("carried");
    if (!carried) {
      carried = document.createElement("div");
      carried.id = "carried";
      carried.hidden = true;
      shopform.appendChild(carried);
    }
    var elsewhere = shopbar.querySelector(".elsewhere");
    if (!elsewhere) {
      elsewhere = document.createElement("span");
      elsewhere.className = "elsewhere";
      // Inline styling only in the built-here case: the old stylesheet has no
      // rule for this, and the note must read as an aside either way.
      elsewhere.style.opacity = ".65";
      (count && count.parentNode ? count.parentNode : shopbar).appendChild(elsewhere);
    }

    var selected = {};
    try { selected = JSON.parse(sessionStorage.getItem(PICK_KEY) || "{}"); } catch (e) { selected = {}; }

    function remember() {
      try { sessionStorage.setItem(PICK_KEY, JSON.stringify(selected)); } catch (e) { /* private mode */ }
    }

    var onPage = {};
    picks.forEach(function (p) { onPage[p.value] = p; });

    function refresh() {
      // Everything picked under a different search rides along as a hidden field,
      // so "Make a list" builds from the whole selection rather than the part of
      // it this view happens to show. Off-screen picks are counted out loud for
      // the same reason: submitting must never include a recipe you can't see
      // without being told it's there.
      var ids = Object.keys(selected);
      var offscreen = [];
      carried.textContent = "";
      ids.forEach(function (id) {
        if (onPage[id]) return;
        offscreen.push(id);
        var hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.name = "id";
        hidden.value = id;
        carried.appendChild(hidden);
      });
      picks.forEach(function (p) {
        p.checked = Object.prototype.hasOwnProperty.call(selected, p.value);
        p.closest(".recipe-card").classList.toggle("picked", p.checked);
      });
      count.textContent = ids.length;
      // Short, because the bar sits on a phone: the title carries the rest.
      elsewhere.textContent = offscreen.length ? " (" + offscreen.length + " elsewhere)" : "";
      elsewhere.title = offscreen.length
        ? offscreen.length + " picked under another search or filter — they're on the list too"
        : "";
      shopbar.hidden = ids.length === 0;
    }

    picks.forEach(function (p) {
      p.addEventListener("change", function () {
        if (p.checked) selected[p.value] = 1;
        else delete selected[p.value];
        remember();
        refresh();
      });
    });

    document.getElementById("clearpick").addEventListener("click", function () {
      selected = {};
      remember();
      refresh();
    });

    // The favourite stars submit this same form to a different action, so a
    // submit is only the END of a selection when it came from "Make a list".
    // e.submitter is the reliable answer where it exists; the click is a fallback
    // for the browsers where it doesn't, since guessing wrong the other way would
    // throw away picks the user is still making.
    var clicked = null;
    shopform.addEventListener("click", function (e) {
      var button = e.target.closest("button");
      if (button) clicked = button;
    });
    shopform.addEventListener("submit", function (e) {
      var by = e.submitter || clicked;
      if (!by || by.hasAttribute("formaction")) return;
      selected = {};
      remember();
    });

    refresh();
  }

  /* ------------------------------------------------- checklist persistence */

  // Ticking off ingredients and steps has to survive the page reload that
  // follows adding a note or a photo — otherwise you lose your place mid-recipe,
  // which is exactly when you can least afford to.
  // The shopping list uses the same mechanism, keyed by which recipes are on it,
  // so ticks survive a reload but a different list starts clean.
  var key = null;
  var cookMatch = location.pathname.match(/\/cook\/(\d+)/);
  if (cookMatch) {
    key = "cook:" + cookMatch[1];
  }
  // Shopping ticks are stored server-side now (they have to survive leaving the
  // page for the library and coming back), so there's nothing to keep here.
  if (!key) return;

  var boxes = document.querySelectorAll(".check input[type=checkbox]");
  var saved = {};
  try { saved = JSON.parse(localStorage.getItem(key) || "{}"); } catch (e) { saved = {}; }

  boxes.forEach(function (box, i) {
    if (saved[i]) {
      box.checked = true;
      box.closest("li").classList.add("done");
    }
    box.addEventListener("change", function () {
      box.closest("li").classList.toggle("done", box.checked);
      var state = {};
      boxes.forEach(function (b, j) { if (b.checked) state[j] = 1; });
      try { localStorage.setItem(key, JSON.stringify(state)); } catch (e) { /* private mode */ }
    });
  });
})();

/* -------------------------------------------- shopping: ticking in place */

// Ticking used to POST, redirect, and re-render the list, which threw you back
// to the top of the page -- and because items are ordered `done, id`, the thing
// you just ticked had also jumped to the bottom of its aisle. Halfway down a
// long list that is a scroll back to your place after every item, one-handed,
// in a shop. The tick is a background POST now: the row updates where it stands
// and the page does not move at all.
//
// The forms still work as forms. No fetch, no JS, a failed request -- the
// submit goes through the normal path, because a list you can't tick off is
// worse than a list that scrolls.
(function () {
  var forms = document.querySelectorAll(".shop form[data-live]");
  if (!forms.length || !window.fetch) return;

  var progress = document.querySelector("[data-progress]");

  function paintProgress(out) {
    if (!progress || typeof out.total !== "number") return;
    var bought = progress.querySelector(".bought");
    var total = progress.querySelector(".total");
    var alldone = progress.querySelector(".alldone");
    if (bought) bought.textContent = out.bought;
    if (total) total.textContent = out.total;
    if (alldone) alldone.textContent = (out.total && out.bought === out.total) ? " · all done" : "";
  }

  // Says so on the row itself rather than in a banner at the top of the page,
  // which is the one place you are guaranteed not to be looking.
  function warn(li) {
    if (!li || li.querySelector(".unsaved")) return;
    var flag = document.createElement("span");
    flag.className = "unsaved";
    flag.textContent = "not saved — tap again";
    (li.querySelector(".for") || li).appendChild(flag);
  }

  forms.forEach(function (form) {
    form.addEventListener("submit", function (e) {
      var li = form.closest("li");
      var isDelete = /\/delete$/.test(form.getAttribute("action") || "");
      e.preventDefault();

      // Optimistic: a tick has to feel instant on a slow connection, which is
      // the only kind you get standing in the back of a shop. Undone below if
      // the request doesn't land.
      var tick = form.querySelector(".tick");
      var wasDone = li && li.classList.contains("done");
      if (isDelete) {
        li.hidden = true;
      } else if (li) {
        li.classList.toggle("done", !wasDone);
        if (tick) tick.textContent = wasDone ? "☐" : "☑";
      }
      var flag = li && li.querySelector(".unsaved");
      if (flag) flag.remove();

      fetch(form.action, {
        method: "POST",
        headers: { "X-Requested-With": "fetch" },
        credentials: "same-origin",
      })
        .then(function (r) {
          if (!r.ok) throw new Error("rejected");
          return r.json();
        })
        .then(function (out) {
          if (isDelete) li.remove();
          paintProgress(out);
        })
        .catch(function () {
          // Put it back exactly as it was: a tick that silently didn't save is
          // how you get home without the milk.
          if (isDelete) {
            li.hidden = false;
          } else if (li) {
            li.classList.toggle("done", wasDone);
            if (tick) tick.textContent = wasDone ? "☑" : "☐";
          }
          warn(li);
        });
    });
  });
})();

/* -------------------------------------------- calories */

// Estimating costs a model call, so it happens AFTER the page has painted and
// updates in place. The recipe you cook from must never wait on a calorie count.
(function () {
  var box = document.querySelector(".calories[data-estimate-url]");
  if (!box || !window.fetch) return;

  var label = box.querySelector(".whence");
  fetch(box.dataset.estimateUrl, { method: "POST" })
    .then(function (r) { return r.json(); })
    .then(function (out) {
      if (out.error) {
        box.classList.remove("stale");
        if (label) label.textContent = "";
        return;
      }
      box.classList.remove("stale");
      box.innerHTML =
        '<span class="kcal">~' + out.per_serving + '</span>' +
        '<span class="per">cal per serving</span>' +
        '<span class="whence">estimated' +
        (out.confident ? "" : " · rough") + "</span>" +
        (out.notes ? '<p class="hint calnote">' + out.notes + "</p>" : "");
    })
    .catch(function () {
      // A failed estimate is not worth a visible error on a recipe page.
      if (label) label.textContent = "";
      box.classList.remove("stale");
    });
})();

/* -------------------------------------------- saturated fat */

// Same pattern as calories: fetched after paint, updated in place, and a
// failure just clears the "working…" label.
(function () {
  var box = document.querySelector(".satfat[data-estimate-url]");
  if (!box || !window.fetch) return;
  var label = box.querySelector(".whence");
  function esc(s) {
    var d = document.createElement("div"); d.textContent = s; return d.innerHTML;
  }
  fetch(box.dataset.estimateUrl, { method: "POST" })
    .then(function (r) { return r.json(); })
    .then(function (out) {
      if (out.error || out.per_serving === null || out.per_serving === undefined) {
        // Keep the stale look: an old figure must not pass for a current one.
        if (label) label.textContent = box.classList.contains("stale")
          ? "couldn’t recalculate — figure may be out of date" : "";
        return;
      }
      box.classList.remove("stale");
      if (out.source === "manual") { location.reload(); return; }
      box.classList.toggle("high", !!out.high);
      box.innerHTML =
        '<span class="sfg">~' + out.per_serving + 'g</span>' +
        '<span class="per">saturated fat per serving · ' + out.share + '% of a ' + out.daily + 'g day</span>' +
        '<span class="whence">estimated' + (out.confident ? "" : " · rough") + "</span>" +
        (out.notes ? '<p class="hint calnote">' + esc(out.notes) + "</p>" : "");
    })
    .catch(function () {
      if (label) label.textContent = box.classList.contains("stale")
        ? "couldn’t recalculate — figure may be out of date" : "";
    });
})();

/* -------------------------------------------- photo viewer */

// Enlarging a cookbook page must never NAVIGATE. Installed to the home screen
// there is no address bar and no back button, so opening a raw image URL is a
// dead end you can only escape by force-quitting the app. This stays on the
// page, and offers four ways out: the X, tapping the backdrop, Escape, and the
// phone's own back gesture (via a history entry pushed on open).
(function () {
  var shots = document.querySelectorAll("img[data-full]");
  if (!shots.length) return;

  var box = null;

  function close(fromPop) {
    if (!box) return;
    box.remove();
    box = null;
    document.body.style.overflow = "";
    // Only unwind the history entry if we weren't called BY the back gesture.
    if (!fromPop && history.state && history.state.photo) history.back();
  }

  function open(src, alt) {
    if (box) return;
    box = document.createElement("div");
    box.className = "lightbox";
    box.innerHTML =
      '<button class="lightbox-close" type="button" aria-label="Close">✕</button>' +
      '<img alt="">';
    box.querySelector("img").src = src;
    box.querySelector("img").alt = alt || "";
    document.body.appendChild(box);
    document.body.style.overflow = "hidden";

    box.querySelector(".lightbox-close").addEventListener("click", function () { close(); });
    // Backdrop only — a tap on the photo itself shouldn't dismiss it while
    // you're reading a quantity off the page.
    box.addEventListener("click", function (e) { if (e.target === box) close(); });

    history.pushState({ photo: true }, "");
  }

  window.addEventListener("popstate", function () { close(true); });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") close();
  });

  shots.forEach(function (img) {
    img.addEventListener("click", function () {
      open(img.dataset.full, img.alt);
    });
  });
})();

/* -------------------------------------------- meal filing */

// Weeknight/weekend only applies to dinner, so the second dropdown appears only
// when dinner is picked. Server-side does the same check — this is just so the
// form doesn't offer a choice that would be discarded.
(function () {
  document.querySelectorAll(".mealpick").forEach(function (form) {
    var meal = form.querySelector('[name=meal_type]');
    var occ = form.querySelector('[name=occasion]');
    if (!meal || !occ) return;
    meal.addEventListener("change", function () {
      occ.hidden = meal.value !== "dinner";
      if (occ.hidden) occ.value = "";
    });
  });
})();

/* -------------------------------------------- streaming cook chat */

// The chat used to be a form POST that re-rendered the whole page, so asking a
// question meant a dead screen for however long the model took, then a repaint
// that threw away your scroll position and which step you were on. The answer
// is the same; it just arrives as it's written.
//
// Strictly an upgrade: without fetch/ReadableStream the form posts as it always
// did, and any failure mid-stream falls back to a reload rather than losing the
// note — which is already saved server-side before a token is generated.
(function () {
  var streaming = window.fetch && window.ReadableStream && window.TextDecoder;

  // Two things below still reload the page deliberately -- a saved adjustment
  // has rewritten the recipe above, and a broken stream needs the real state
  // back. Neither is a reason to lose your place: mid-cook you are somewhere
  // specific in a list of steps with your hands full, and coming back at the
  // top of the page means finding step seven again. Chrome happens to restore
  // scroll on a programmatic reload; iOS does not, so do it explicitly.
  var PLACE = "place:" + location.pathname;

  function keepPlace() {
    try { sessionStorage.setItem(PLACE, String(window.scrollY)); } catch (e) { /* private mode */ }
  }

  (function restorePlace() {
    var y = null;
    try { y = sessionStorage.getItem(PLACE); } catch (e) { return; }
    if (y === null) return;
    try { sessionStorage.removeItem(PLACE); } catch (e) { /* nothing to clean */ }
    y = parseInt(y, 10) || 0;
    // Twice: images and fonts land after this script does, and the page has to
    // be tall enough for the scroll to take.
    window.scrollTo(0, y);
    window.addEventListener("load", function () { window.scrollTo(0, y); });
  })();

  document.querySelectorAll("form[data-stream]").forEach(function (form) {
    if (!streaming) return;

    var log = document.getElementById("chat-log");
    var box = form.querySelector("textarea[name=text]");
    var send = form.querySelector('button[type=submit]');
    var status = form.querySelector(".upload-status");
    var photo = form.querySelector('input[type=file]');
    if (!log || !box) return;

    function bubble(role, text) {
      var turn = document.createElement("div");
      turn.className = "turn " + role;
      var b = document.createElement("div");
      b.className = "bubble";
      b.textContent = text;
      turn.appendChild(b);
      log.appendChild(turn);
      log.hidden = false;
      return b;
    }

    form.addEventListener("submit", function (e) {
      var text = box.value.trim();
      var hasPhoto = photo && photo.files && photo.files.length;
      if (!text && !hasPhoto) return;          // nothing to send; let it be
      e.preventDefault();

      var data = new FormData(form);
      // Your own words appear instantly — the wait is for the answer, not for
      // confirmation that the app heard you.
      bubble("user", text || "(photo)");
      var answer = bubble("assistant", "");
      answer.classList.add("streaming");
      box.value = "";
      // Nothing scrolls. The answer builds directly above the box you just typed
      // in, so it is already where you're looking, and the page staying exactly
      // where you left it matters more than following the last word of a
      // sentence -- you are reading a step off this screen with your hands full.

      fetch(form.dataset.stream, { method: "POST", body: data })
        .then(function (res) {
          if (!res.ok || !res.body) throw new Error("stream unavailable");
          var reader = res.body.getReader();
          var decoder = new TextDecoder();
          var buffer = "";
          var saved = 0;

          return (function pump() {
            return reader.read().then(function (chunk) {
              if (chunk.done) return saved;
              buffer += decoder.decode(chunk.value, { stream: true });
              // Frames are newline-delimited; a partial one stays in the buffer.
              var frames = buffer.split("\n\n");
              buffer = frames.pop();
              frames.forEach(function (frame) {
                var line = frame.replace(/^data: /, "").trim();
                if (!line) return;
                var msg;
                try { msg = JSON.parse(line); } catch (err) { return; }
                if (msg.type === "text") {
                  answer.textContent += msg.delta;
                } else if (msg.type === "status") {
                  if (status) status.textContent = msg.message;
                } else if (msg.type === "error") {
                  answer.textContent = msg.message;
                  answer.classList.add("hint");
                } else if (msg.type === "done") {
                  saved = msg.saved || 0;
                }
              });
              return pump();
            });
          })();
        })
        .then(function (saved) {
          answer.classList.remove("streaming");
          if (send) { send.disabled = false; send.textContent = "Send"; }
          if (status) status.textContent = "";
          if (photo) photo.value = "";
          // An adjustment just rewrote the recipe above, so what's on screen is
          // stale — reload to show the version you'd now be cooking from.
          if (saved) { keepPlace(); window.location.reload(); }
        })
        .catch(function () {
          // Never leave the answer stranded: the question and anything the tool
          // loop saved are already committed, so a reload shows the real state.
          keepPlace();
          window.location.reload();
        });
    });
  });

  // The paths that don't stream still navigate: no fetch/ReadableStream, or an
  // empty box so the form posts as a form. Both come back to this same URL, so
  // remember the place for them too -- unless the handler above took the submit,
  // in which case the page isn't going anywhere and a stored place would be
  // restored on some unrelated visit later.
  document.querySelectorAll("form[data-stream]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!e.defaultPrevented) keepPlace();
    });
  });
})();

/* -------------------------------------------- keep the current tab in view */

// A horizontally scrolled strip resets to the far left on every page load, so
// tapping a tab near the right-hand end reloaded the page with that tab pushed
// off-screen: the content below was right, but the navigation looked as though
// nothing had been selected. Bring whatever is current back into view.
//
// Deliberately generic (every `overflow-x: auto` strip with an `.on` child) and
// guarded by querySelectorAll, so it costs nothing on pages that have none and
// covers any strip added later without being wired up again.
(function () {
  document.querySelectorAll(".tabs, .chips").forEach(function (strip) {
    var current = strip.querySelector(".on");
    if (!current || strip.scrollWidth <= strip.clientWidth) return;

    // Not scrollIntoView(): its inline option also scrolls the nearest
    // VERTICALLY scrollable ancestor, which on a long library page jumps you
    // down past the tabs you were trying to see. Setting scrollLeft moves this
    // strip and nothing else.
    var centred = current.offsetLeft - (strip.clientWidth - current.offsetWidth) / 2;
    var max = strip.scrollWidth - strip.clientWidth;
    strip.scrollLeft = Math.max(0, Math.min(centred, max));
  });
})();

/* -------------------------------------------- copy a block of text out */

// The shopping list travels as plain text — into Messages, into Notes, to
// whoever is doing the shop instead of you. The text is already in the page, so
// this never touches the network: the one place you reliably want a copy of the
// list is the one place the signal is worst.
//
// Two paths on purpose. navigator.clipboard needs a secure context and a user
// gesture and is absent or blocked often enough that it can't be the only route;
// execCommand("copy") is deprecated and still the one that works when it isn't.
// If both fail the textarea is left selected, so the phone's own Copy is one tap
// away and the button's job has been done by other means. The button starts
// hidden and is revealed here — without this script it would do nothing, and a
// dead button is worse than no button when the textarea beside it already works.
(function () {
  document.querySelectorAll("[data-copy]").forEach(function (btn) {
    var target = document.querySelector(btn.dataset.copy);
    if (!target) return;

    var label = btn.textContent;
    btn.hidden = false;

    function say(msg) {
      btn.textContent = msg;
      setTimeout(function () { btn.textContent = label; }, 2000);
    }

    function legacy() {
      try { return document.execCommand("copy"); } catch (e) { return false; }
    }

    btn.addEventListener("click", function () {
      // Select first, always: it's what makes the fallbacks possible, and it
      // shows you exactly what went to the clipboard.
      target.focus();
      target.select();
      target.setSelectionRange(0, target.value.length);   // iOS ignores select()

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(target.value).then(function () {
          say("Copied ✓");
        }).catch(function () {
          say(legacy() ? "Copied ✓" : "Selected — now press Copy");
        });
        return;
      }
      say(legacy() ? "Copied ✓" : "Selected — now press Copy");
    });
  });
})();
