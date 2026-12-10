# Golf Caddie

An on-course caddie on your phone that knows your game, a weekly practice coach, and
scorekeeping for Wolf and Vegas. Flask + plain HTML/JS, no build step.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                          # ANTHROPIC_API_KEY for the caddie; the rest is optional
.venv/bin/python src/server.py                # http://localhost:5001
.venv/bin/python -m unittest discover tests && npm test
```

For sample data: `GOLF_DATA=/tmp/golf/data GOLF_PROFILE=/tmp/golf/profile .venv/bin/python demo_seed.py`,
then start the server with the same two settings.

See SPEC.md for what each part does and needs, and CLAUDE.md for how the code is organized.
