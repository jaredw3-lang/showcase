"""What each exercise targets, shown under its name everywhere it's listed.

Looked up by NAME, like "last time" (db.py), so it follows an exercise through
renames by the coach, imports, and old session snapshots without a schema
change. RULES is checked in order and the first rule whose keywords ALL appear
in the lowercased name wins, so put specific names above general ones
("split squat" before "squat", "cross-bench pullover" before "pullover").

"Stretches:" marks mobility work (the muscle being lengthened); everything else
is the muscle doing the work, primary first. A name that matches nothing shows
nothing — add a rule (test: `python3 muscles.py` lists every program exercise
that has no match).
"""
import re

S = "Stretches: "

RULES = [
    # --- warm-ups, golf, general movement
    (["brisk walk"], "Whole body warm-up · legs · heart rate"),
    (["jumping jack"], "Whole body warm-up · legs · heart rate"),
    (["arm circles", "hip hinge"], "Shoulders (rotator cuff, delts) · hamstrings · glutes"),
    (["overhead reaches"], S + "lats · chest — plus shoulders"),
    (["med-ball slam"], "Power: lats · abs · glutes · hips"),
    (["rotational wall throw"], "Power: glutes · obliques · upper back (the swing sequence)"),
    (["med-ball rollout"], "Core (anti-extension) · lats · shoulders"),
    (["push-up"], "Chest · front delts · triceps · core"),
    (["cossack"], "Adductors (inner thigh) · glutes · quads — loaded end range"),
    (["left quad release"], "Quads (release — left quad knots drive the knee pain)"),
    (["floor press"], "Chest · triceps · front delts"),
    (["single-leg rdl"], "Hamstrings · glutes · hip stabilizers"),
    (["arm circles", "leg swings"], "Shoulders (rotator cuff, delts) · hips (flexors, glutes, adductors)"),
    (["arm circles"], "Shoulders (rotator cuff, delts) · upper back"),
    (["leg swings"], "Hips (flexors, glutes, adductors) · hamstrings"),
    (["ramped swings"], "Rotational chain: glutes · obliques · upper back · lats · forearms"),
    (["club", "behind", "shoulders"], "Upper back (thoracic rotators) · obliques · hips"),
    (["club", "rotation", "lunge"], S + "hip flexors · quads — plus obliques, upper-back rotation"),
    (["split-stance", "rotation"], "Obliques · upper back (thoracic rotation)"),
    (["hip hinge", "club"], "Hamstrings · glutes · spinal erectors (posture)"),
    (["hip hinge", "reach"], S + "hamstrings — plus glutes, lats"),
    (["inchworm"], S + "hamstrings · calves — plus core, shoulders"),
    (["pulsing lunge"], S + "hip flexors (psoas) · quads — plus glutes"),
    (["quad pull"], S + "quads · hip flexors — plus upper-back rotation"),
    (["world's greatest"], S + "hip flexors · hamstrings · groin · upper back"),

    # --- feet, ankles, calves
    (["big toe"], S + "big-toe flexors · plantar fascia · foot"),
    (["calf", "raise"], "Calves (gastroc, soleus) — stretched, then strengthened from the bottom"),
    (["ankle"], S + "soleus · Achilles (ankle dorsiflexion)"),
    (["tibialis"], "Tibialis anterior (shins)"),

    # --- knee-dominant legs
    (["patrick step"], "Quads (VMO) · knee tendons · glute med"),
    (["split squat"], "Quads · glutes · adductors — knee tendons at end range"),
    (["wall sit"], "Quads · patellar tendon (isometric — calms a cranky knee)"),
    (["side-lying hip raise"], "Glute medius (side hip) — keeps the knee from caving in"),
    (["lateral step-down"], "Quads · glute medius — knee tracking over the toes"),
    (["lateral lunge"], "Adductors (inner thigh) · glutes · quads"),
    (["lead-leg rotation"], "Glute medius · hip rotators · obliques — lead knee resists the twist"),
    (["goblet squat"], "Quads · glutes · adductors · upper back"),
    (["deep squat hold"], S + "adductors · ankles · hips (squat depth)"),
    (["bodyweight squat"], "Quads · glutes"),
    (["squat"], "Quads · glutes · adductors"),

    # --- hinge, glutes, posterior chain
    (["romanian deadlift"], "Hamstrings · glutes · spinal erectors"),
    (["hip thrust"], "Glutes · hamstrings"),
    (["glute bridge"], "Glutes · hamstrings · core"),
    (["jefferson curl"], "Spinal erectors · hamstrings (loaded stretch)"),
    (["toe touch"], S + "hamstrings · calves — plus quads, foot stabilizers"),

    # --- hip and quad mobility
    (["couch stretch"], S + "quads (rectus femoris) · hip flexors"),
    (["foam roll", "quad"], "Quads (release — left quad knots drive the knee pain)"),
    (["90/90"], S + "hip rotators · glutes · deep hip (both rotations)"),
    (["butterfly"], S + "adductors (groin)"),
    (["frog"], S + "adductors (groin)"),
    (["figure-4"], S + "glutes · piriformis"),
    (["child's pose"], S + "lats · lower back · hips"),
    (["hip flexor stretch"], S + "hip flexors (psoas) · quads"),
    (["lunge with reach"], S + "hip flexors · quads — plus lats, upper-back rotation"),
    (["thoracic extension"], "Mid back (thoracic extension) · stretches chest, abs"),

    # --- push
    (["incline", "press"], "Upper chest · front delts · triceps"),
    (["bench press"], "Chest · front delts · triceps"),
    (["arnold press"], "Delts (front, side) · triceps · upper chest"),
    (["overhead press"], "Delts · triceps · upper chest · core (brace)"),
    (["lateral raise"], "Side delts"),
    (["dips"], "Triceps · chest · front delts"),

    # --- pull, shoulders, upper back
    (["renegade row"], "Lats · mid back · core (anti-rotation) · obliques"),
    (["row"], "Lats · mid back (rhomboids, traps) · rear delts · biceps"),
    (["cross-bench pullover"], "Lats (loaded stretch) · chest · serratus"),
    (["pullover"], "Lats (loaded stretch) · chest · serratus"),
    (["external rotation"], "Rotator cuff (infraspinatus, teres minor)"),
    (["trap-3"], "Lower traps · shoulder-blade stabilizers"),
    (["powell"], "Rear delts · mid back"),
    (["face pull"], "Rear delts · mid/lower traps · rotator cuff"),
    (["pull-apart"], "Rear delts · rhomboids · mid traps"),
    (["lat pulldown"], "Lats · mid back · biceps (the vertical pull)"),
    (["farmer"], "Grip · traps · core · whole body"),
    (["suitcase carry"], "Obliques · quadratus lumborum (anti-side-bend) · grip · traps"),

    # --- core
    (["plank"], "Core (anti-extension) · obliques · shoulders"),
    (["dead bug"], "Deep core (transverse abdominis) · hip flexors"),
    (["russian twist"], "Obliques · abs"),

    # --- neck, shoulders, chest stretches
    (["chin tuck"], "Deep neck flexors"),
    (["levator"], S + "levator scapulae (side/back of neck)"),
    (["upper trap"], S + "upper traps"),
    (["chest opener"], S + "chest (pecs) · front delts"),
    (["pec"], S + "chest (pecs) · front delts"),
    (["lat stretch"], S + "lats"),
    (["cross-body shoulder"], S + "rear delts · posterior shoulder capsule"),
]


def for_exercise(name):
    n = re.sub(r"\s+", " ", (name or "").lower().replace("’", "'"))
    for keys, text in RULES:
        if all(k in n for k in keys):
            return text
    return ""


if __name__ == "__main__":
    import db
    conn = db.connect()
    rows = conn.execute("SELECT DISTINCT name FROM exercises WHERE active = 1 ORDER BY name").fetchall()
    missing = [r["name"] for r in rows if not for_exercise(r["name"])]
    for r in rows:
        print(f"{r['name']:48} {for_exercise(r['name']) or '— NO MATCH'}")
    raise SystemExit(f"\n{len(missing)} without a match" if missing else 0)
