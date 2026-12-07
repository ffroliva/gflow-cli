#!/usr/bin/env bash
# Make a three-take talking-avatar video with gflow-cli.
# Walkthrough, requirements and costs: docs/AVATAR_VIDEO_RECIPE.md
#
# Usage (Bash; Git Bash on Windows):
#   PROFILE=my-profile OUT=avatar-out bash examples/avatar-video/make_video.sh
#
# Spends Flow credits: about 48 for the three takes with omni-1.2-flash. Each take carries
# --max-credits, so a take that Flow quotes higher is refused before it is submitted (exit 45).
# A step whose output file already exists (and is not empty) is skipped, so a re-run never
# pays twice. Takes are named tk01..tk03, the name clip_qa.py checks as a single take.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PROMPTS="$HERE/prompts"
OUT=${OUT:-avatar-out}
NAME=${NAME:-Avalyn}
VOICE=${VOICE:-Sulafat}
MODEL=${MODEL:-omni-1.2-flash}
PY=${PYTHON:-python3}
PROFILE_ARGS=()
if [ -n "${PROFILE:-}" ]; then PROFILE_ARGS=(--profile "$PROFILE"); fi
mkdir -p "$OUT"

# run CMD... and keep its stdout in FILE only when it succeeds: to_file FILE CMD...
to_file() { local f=$1; shift; "$@" > "$f.tmp" && mv "$f.tmp" "$f"; }

# read one key path from a JSON file: field FILE key [key ...]
field() { "$PY" -c 'import json,sys
d = json.load(open(sys.argv[1]))
for k in sys.argv[2:]:
    d = d[k]
print(d)' "$@"; }

# 1. A Flow project holds the character and every generation.
if [ -z "${PROJECT:-}" ]; then
  [ -s "$OUT/project.json" ] || to_file "$OUT/project.json" gflow project create --name "$NAME avatar" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} --json
  PROJECT=$(field "$OUT/project.json" project_id)
fi
echo "project: $PROJECT"

# 2. A front-on portrait is the face the character keeps (image quota, no video credits).
[ -s "$OUT/portrait.png" ] || gflow image t2i "$(cat "$PROMPTS/portrait.txt")" \
  --model nano2 --aspect 1:1 --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} --out-file "$OUT/portrait.png"

# 3. The character: face, voice and personality, reusable in every take.
[ -s "$OUT/character.json" ] || to_file "$OUT/character.json" gflow character create --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
  --name "$NAME" --image "$OUT/portrait.png" --voice "$VOICE" \
  --personality "$(cat "$PROMPTS/personality.txt")" --json
ENTITY=$(field "$OUT/character.json" character entity_id)
echo "character: $NAME ($ENTITY)"

# 4. A teaser still of the character in the set: thumbnail, and a check of the look.
[ -s "$OUT/teaser.png" ] || gflow image t2i "$(cat "$PROMPTS/teaser.txt")" \
  --aspect 16:9 --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
  --reference-entity "$ENTITY" --reference-entity-name "$NAME" --out-file "$OUT/teaser.png"

# 5. Three takes, one camera angle each, the character attached to every one.
take() { # take N SECONDS CAP
  local out="$OUT/tk0$1.mp4"
  [ -s "$out" ] && return 0
  gflow video r2v "$(cat "$PROMPTS/take$1.txt")" --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
    --reference-entity "$ENTITY" --reference-entity-name "$NAME" \
    --model "$MODEL" --duration "$2" --aspect 16:9 --max-credits "$3" \
    --out-file "$out" --json > "$OUT/tk0$1.json"
}
take 1 5 15
take 2 5 15
take 3 6 18

# 6. Check every take before joining them: see the recipe's "Check each take".
if [ -n "${GFLOW_REPO:-}" ]; then
  for n in 1 2 3; do "$PY" "$GFLOW_REPO/skills/video-production/clip_qa.py" "$OUT/tk0$n.mp4"; done
else
  echo "Set GFLOW_REPO to a gflow-cli checkout to run the lip-sync check (clip_qa.py)."
fi

# 7. Join the takes (no credits).
[ -s "$OUT/cut.mp4" ] || gflow video assemble "$OUT/tk01.mp4" "$OUT/tk02.mp4" "$OUT/tk03.mp4" --out-file "$OUT/cut.mp4"
echo "done: $OUT/cut.mp4"
