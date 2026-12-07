#!/usr/bin/env bash
# Make a three-take talking-avatar video with gflow-cli.
# Walkthrough, requirements and costs: docs/AVATAR_VIDEO_RECIPE.md
#
# Usage, from the root of a gflow-cli checkout (Bash; Git Bash on Windows):
#   PROFILE=my-profile OUT=avatar-out GFLOW_REPO="$PWD" bash examples/avatar-video/make_video.sh
# PROFILE falls back to GFLOW_EXAMPLE_PROFILE, as in the other examples.
#
# The script checks lip sync, not the words: watch every take before you use the cut.
#
# Needs gflow-cli with the `chain` extra (`gflow video assemble` uses PyAV), and ffmpeg and
# ffprobe on PATH for the lip-sync check.
#
# Spends Flow credits: about 48 for the three takes with omni-1.2-flash. Each take carries
# --max-credits, so a take that Flow quotes higher is refused before it is submitted (exit 45).
# A step whose output file exists (and is not empty) is skipped, so a re-run does not pay
# again for a take that was saved. Takes are named tk01..tk03, the name clip_qa.py judges
# as a single take. The cut is rebuilt whenever a take is newer than it.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
PROMPTS="$HERE/prompts"
OUT=${OUT:-avatar-out}
# The prompt files describe "Avalyn"; edit them too if you change the name.
AVATAR_NAME=${AVATAR_NAME:-Avalyn}
VOICE=${VOICE:-Sulafat}
PY=${PYTHON:-python3}
PROFILE=${PROFILE:-${GFLOW_EXAMPLE_PROFILE:-}}
PROFILE_ARGS=()
if [ -n "$PROFILE" ]; then PROFILE_ARGS=(--profile "$PROFILE"); fi
mkdir -p "$OUT"

# run CMD... and keep its stdout in FILE only when it succeeds: to_file FILE CMD...
to_file() { local f=$1; shift; "$@" > "$f.tmp" && mv "$f.tmp" "$f"; }

# read one key path from a JSON file: field FILE key [key ...]
field() { "$PY" -c 'import json,sys
d = json.load(open(sys.argv[1]))
for k in sys.argv[2:]:
    d = d[k]
print(d)' "$@"; }

# the saved image NAME.*: gflow fixes the suffix to the bytes Flow sent (portrait.jpg for a JPEG)
saved() { ls "$OUT/$1".* 2>/dev/null | head -1; }

# 1. A Flow project holds the character and every generation.
if [ -z "${PROJECT:-}" ]; then
  [ -s "$OUT/project.json" ] || to_file "$OUT/project.json" gflow project create --name "$AVATAR_NAME avatar" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} --json
  PROJECT=$(field "$OUT/project.json" project_id)
fi
echo "project: $PROJECT"

# 2. A front-on portrait is the face the character keeps (image quota, no video credits).
[ -n "$(saved portrait)" ] || gflow image t2i "$(cat "$PROMPTS/portrait.txt")" \
  --model nano2 --aspect 1:1 --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} --out-file "$OUT/portrait.png"
PORTRAIT=$(saved portrait)

# 3. The character: face, voice and personality, reusable in every take.
[ -s "$OUT/character.json" ] || to_file "$OUT/character.json" gflow character create --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
  --name "$AVATAR_NAME" --image "$PORTRAIT" --voice "$VOICE" \
  --personality "$(cat "$PROMPTS/personality.txt")" --json
ENTITY=$(field "$OUT/character.json" character entity_id)
echo "character: $AVATAR_NAME ($ENTITY)"

# 4. A teaser still of the character in the set: thumbnail, and a check of the look.
[ -n "$(saved teaser)" ] || gflow image t2i "$(cat "$PROMPTS/teaser.txt")" \
  --aspect 16:9 --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
  --reference-entity "$ENTITY" --reference-entity-name "$AVATAR_NAME" --out-file "$OUT/teaser.png"

# 5. Three takes, one camera angle each, the character attached to every one. The durations
#    and caps are for omni-1.2-flash, which accepts any whole number of seconds from 3 to 15.
take() { # take N SECONDS CAP
  local out="$OUT/tk0$1.mp4"
  [ -s "$out" ] && return 0
  gflow video r2v "$(cat "$PROMPTS/take$1.txt")" --project "$PROJECT" ${PROFILE_ARGS[@]+"${PROFILE_ARGS[@]}"} \
    --reference-entity "$ENTITY" --reference-entity-name "$AVATAR_NAME" \
    --model omni-1.2-flash --duration "$2" --aspect 16:9 --max-credits "$3" \
    --out-file "$out" --json > "$OUT/tk0$1.json" || { rm -f "$out"; cat "$OUT/tk0$1.json" >&2; return 1; } # no half-copied take to skip next run
}
take 1 5 15
take 2 5 15
take 3 6 18

# 6. Check every take before joining them. DRIFT (out of sync) or REFUSED (truncated, or no
#    audio) stops the script; CHECK means the detector could not decide, so watch that take.
#    SKIP_QA=1 joins the takes anyway.
if [ -n "${GFLOW_REPO:-}" ] && [ -z "${SKIP_QA:-}" ]; then
  # given a folder, clip_qa.py checks every <xx00>.mp4 in it: the three takes, not the cut
  qa=$("$PY" "$GFLOW_REPO/skills/video-production/clip_qa.py" "$OUT")
  echo "$qa"
  if echo "$qa" | grep -qE '^(DRIFT|REFUSED)'; then
    echo "A take drifts or is broken: fix or re-download it (recipe step 6), or re-run with SKIP_QA=1." >&2
    exit 3
  fi
elif [ -z "${GFLOW_REPO:-}" ]; then
  echo "Set GFLOW_REPO to a gflow-cli checkout to run the lip-sync check (clip_qa.py)."
fi

# 7. Join the takes (no credits). Rebuilt whenever a take is newer than the cut.
stale=""
for n in 1 2 3; do [ "$OUT/tk0$n.mp4" -nt "$OUT/cut.mp4" ] && stale=1; done
if [ -n "$stale" ] || [ ! -s "$OUT/cut.mp4" ]; then
  rm -f "$OUT/cut.mp4"
  gflow video assemble "$OUT/tk01.mp4" "$OUT/tk02.mp4" "$OUT/tk03.mp4" --out-file "$OUT/cut.mp4"
fi
echo "done: $OUT/cut.mp4"
