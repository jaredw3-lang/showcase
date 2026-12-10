# Showcase repo: notes for Claude

- Each app in `apps/` (and `assistant/`, `todo-agent/`) is self-contained; read its own
  `SPEC.md`/`README.md` and `CLAUDE.md`/`AGENTS.md` before changing it. Run its tests after
  changes (`python -m unittest discover tests`; Chief of Staff needs `-s tests -t .`; Golf
  Caddie also `npm test`).
- `shared/demo.py` is the source of the demo layer; after editing it, copy it into every app
  (`for a in apps/*/; do cp shared/demo.py "$a"; done; mv apps/golf-caddie/demo.py apps/golf-caddie/src/`).
- Demo data must stay invented: no real names, addresses, accounts or health details, and no
  text or photos copied from other sites or books. Never any of the owner's real expenses in
  the budget app (not even store names they use). The household is Alex and Sam.
- Never set `ANTHROPIC_API_KEY` for the public demos.
