#!/usr/bin/env bash
# Make a three-take talking-avatar video with gflow-cli.
# Walkthrough, requirements and costs: docs/AVATAR_VIDEO_RECIPE.md
#
# Usage (Bash; Git Bash on Windows):
#   PROFILE=my-profile OUT=avatar-out bash examples/avatar-video/make_video.sh
#
# Spends Flow credits: about 48 for the three takes with omni-1.2-flash. Each take carries
# --max-credits, so a take that Flow quotes higher is refused before it is submitted (exit 45).
# A step whose output file already exists is skipped, so a re-run never pays twice.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PROMPTS="$HERE/prompts"
OUT=${OUT:-avatar-out}
NAME=${NAME:-Avalyn}
VOICE=${VOICE:-Sulafat}
MODEL=${MODEL:-omni-1.2-flash}
PROFILE_ARGS=()
if [ -n "${PROFILE:-}" ]; then PROFILE_ARGS=(--profile "$PROFILE"); fi
mkdir -p "$OUT"

# read one key path from a JSON file: field FILE key [key ...]
field() { python -c 'import json,sys
d = json.load(open(sys.argv[1]))
for k in sys.argv[2:]:
    d = d[k]
print(d)' "$@"; }

# 1. A Flow project holds the character and every generation.
if [ -z "${PROJECT:-}" ]; then
  [ -f "$OUT/project.json" ] || gflow project create --name "$NAME avatar" "${PROFILE_ARGS[@]}" --json > "$OUT/project.json"
  PROJECT=$(field "$OUT/project.json" project_id)
fi
echo "project: $PROJECT"

# 2. A front-on portrait is the face the character keeps (image quota, no video credits).
[ -f "$OUT/portrait.png" ] || gflow image t2i "$(cat "$PROMPTS/portrait.txt")" \
  --model nano2 --aspect 1:1 --project "$PROJECT" "${PROFILE_ARGS[@]}" --out-file "$OUT/portrait.png"

# 3. The character: face, voice and personality, reusable in every take.
[ -f "$OUT/character.json" ] || gflow character create --project "$PROJECT" "${PROFILE_ARGS[@]}" \
  --name "$NAME" --image "$OUT/portrait.png" --voice "$VOICE" \
  --personality "$(cat "$PROMPTS/personality.txt")" --json > "$OUT/character.json"
ENTITY=$(field "$OUT/character.json" character entity_id)
echo "character: $NAME ($ENTITY)"

# 4. A teaser still of the character in the set: thumbnail, and a check of the look.
[ -f "$OUT/teaser.png" ] || gflow image t2i "$(cat "$PROMPTS/teaser.txt")" \
  --aspect 16:9 --project "$PROJECT" "${PROFILE_ARGS[@]}" \
  --reference-entity "$ENTITY" --reference-entity-name "$NAME" --out-file "$OUT/teaser.png"

# 5. Three takes, one camera angle each, the character attached to every one.
take() { # take N SECONDS CAP
  [ -f "$OUT/take$1.mp4" ] && return 0
  gflow video r2v "$(cat "$PROMPTS/take$1.txt")" --project "$PROJECT" "${PROFILE_ARGS[@]}" \
    --reference-entity "$ENTITY" --reference-entity-name "$NAME" \
    --model "$MODEL" --duration "$2" --aspect 16:9 --max-credits "$3" \
    --out-file "$OUT/take$1.mp4" --json > "$OUT/take$1.json"
}
take 1 5 15
take 2 5 15
take 3 6 18

# 6. Check every take before joining them: see the recipe's "Check each take".
if [ -n "${GFLOW_REPO:-}" ]; then
  for n in 1 2 3; do python "$GFLOW_REPO/skills/video-production/clip_qa.py" "$OUT/take$n.mp4"; done
else
  echo "Set GFLOW_REPO to a gflow-cli checkout to run the lip-sync check (clip_qa.py)."
fi

# 7. Join the takes (no credits).
gflow video assemble "$OUT/take1.mp4" "$OUT/take2.mp4" "$OUT/take3.mp4" --out-file "$OUT/cut.mp4"
echo "done: $OUT/cut.mp4"
