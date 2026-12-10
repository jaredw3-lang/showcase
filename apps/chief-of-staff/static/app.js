/* Progressive enhancement only. Every action in this app is a form POST that
   works with this file missing — these are conveniences, not the mechanism.
   Loaded from base.html on every page; each handler guards itself, so a page
   without the relevant markup simply does nothing. */

// --- quick-date chips on the add box -------------------------------------
// Sets the hidden day field so "Tomorrow" is one tap rather than a date
// picker. These chips set a soft date -- the day you'll do it -- never a hard
// deadline, which is what those words have always meant in English.
// The plain <input type=text> still submits fine without this.
document.querySelectorAll('[data-quickdate]').forEach(function (group) {
    var form = group.closest('form');
    if (!form) return;
    var hidden = form.querySelector('input[name=day]');
    group.querySelectorAll('button[data-val]').forEach(function (btn) {
        btn.addEventListener('click', function () {
            if (hidden) hidden.value = btn.dataset.val;
            group.querySelectorAll('button').forEach(function (b) {
                b.classList.toggle('sel', b === btn);
            });
        });
    });
});

// --- only show the rule fields that apply --------------------------------
(function () {
    var picker = document.querySelector('[data-rulekind]');
    var fields = document.querySelector('[data-rulefields]');
    if (!picker || !fields) return;

    function sync() {
        fields.querySelectorAll('[data-for]').forEach(function (cell) {
            var applies = cell.dataset.for.split(' ').indexOf(picker.value) !== -1;
            cell.hidden = !applies;
        });
    }
    picker.addEventListener('change', sync);
    sync();
})();

// --- close an open row menu when you tap elsewhere -----------------------
// <details> has no built-in dismiss; without this you'd have to tap the same
// ⋯ again, which is annoying when you meant to open a different row.
document.addEventListener('click', function (event) {
    document.querySelectorAll('details.more[open]').forEach(function (menu) {
        if (!menu.contains(event.target)) menu.removeAttribute('open');
    });
});

document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    document.querySelectorAll('details.more[open]').forEach(function (menu) {
        menu.removeAttribute('open');
    });
});

// --- packing list: tick without reloading the page -----------------------
// The form POST works on its own; this sends it in the background and flips
// the row in place so the list doesn't jump to the top after every tap.
document.querySelectorAll('form[data-pack]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
        if (!window.fetch) return;
        event.preventDefault();
        var field = form.querySelector('input[name=packed]');
        var packed = field.value === '1';
        fetch(form.action, {method: 'POST', body: new FormData(form),
                            headers: {'X-Requested-With': 'fetch'}, credentials: 'same-origin'})
            .then(function (r) {
                // 204 means saved; anything else (e.g. sent to sign-in) -> plain submit
                if (r.status !== 204) { form.submit(); return; }
                form.classList.toggle('packed', packed);
                form.querySelector('.box').textContent = packed ? '✓' : '';
                form.querySelector('button').setAttribute('aria-pressed', packed);
                field.value = packed ? '0' : '1';
                var count = document.querySelector('#packing h2 .n');
                if (count) {
                    var left = document.querySelectorAll('form[data-pack]:not(.packed)').length;
                    count.textContent = left + ' to pack';
                }
            })
            .catch(function () { form.submit(); });
    });
});
