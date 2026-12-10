# Workouts: spec

## The model

| Thing | Meaning |
|---|---|
| Program | workouts → blocks → exercises. `rotation=1` workouts alternate (A, B, A, ...); others are on-demand (a mobility routine). |
| Session | one workout done once. Starting it freezes a snapshot, so old sessions read right after the program changes. |
| Set | weight (per dumbbell) + reps, or seconds, logged against a session. |
| Change | a proposed edit to the program (swap, retune, add, remove). Coach-made changes start as *suggested*; confirming applies them; any change can be reverted. |
| Learning | something you found out about your body or training, tied to where it shows up in the program. |
| Page | a reference note (mobility, progression rules), light markdown. |

## Features

| Feature | Where | Needs |
|---|---|---|
| Today: the next workout in the rotation, resume an open session | `/` | nothing |
| Log sets with last time's numbers shown | session screen | nothing |
| History of sessions; progress for one lift | `/history`, `/lift` | nothing |
| Program view and manual edits | `/program/<code>`, `/changes` | nothing |
| Coach chat that knows the program and history and proposes changes | `/coach`, `coach.py` | `ANTHROPIC_API_KEY` |
| Import a training doc (notes, a Claude artifact) into workouts | `/import`, `importer.py` | `ANTHROPIC_API_KEY` |
| Muscles worked under each exercise name | `muscles.py` | nothing |
| Notes pages and learnings | `/notes` | nothing |
| Password login | `WORKOUTS_PASSWORD` | set it before putting the app online |

## Data

One SQLite file, `data/workouts.db` (or `$WORKOUTS_DB`). `backup.py` keeps the last 14
nightly copies.
