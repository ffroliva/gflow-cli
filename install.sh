#!/usr/bin/env bash
# POSIX installer for gflow-cli (Linux and macOS, Bash 3.2 compatible).
set -euo pipefail

UV_VERSION="0.14.0"
UV_BASE_URL="https://github.com/astral-sh/uv/releases/download/${UV_VERSION}"
NON_INTERACTIVE=0; TMP_WORK=""; ORIG_PWD="$(pwd -P)"; ORIG_PATH="${PATH:-}"

usage() {
  printf 'Usage: install.sh [--non-interactive] [-h|--help]\n'
  printf 'Installs gflow-cli via uv (bootstrapping pinned uv %s if needed) and runs `gflow setup`.\n' "$UV_VERSION"
}
err() { printf 'gflow install: %s\n' "$*" >&2; }
die() { err "$*"; exit 11; }
cleanup() { cd "$ORIG_PWD" 2>/dev/null || true; [ -n "${TMP_WORK:-}" ] && [ -d "$TMP_WORK" ] && rm -rf "$TMP_WORK"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --non-interactive) NON_INTERACTIVE=1 ;;
    -h|--help) usage; exit 0 ;;
    *) err "Unknown option: $1"; usage >&2; exit 2 ;;
  esac
  shift
done

resolve_path() {
  local p="$1" dir link i=0
  while [ -L "$p" ] && [ "$i" -lt 40 ]; do
    dir="$(cd -P "$(dirname "$p")" 2>/dev/null && pwd -P)" || return 1
    link="$(readlink "$p")" || return 1
    case "$link" in /*) p="$link" ;; *) p="$dir/$link" ;; esac
    i=$((i + 1))
  done
  dir="$(cd -P "$(dirname "$p")" 2>/dev/null && pwd -P)" || return 1
  [ "$dir" = "/" ] && printf '/%s\n' "$(basename "$p")" || printf '%s/%s\n' "$dir" "$(basename "$p")"
}
sanitize_path() {
  local rest="${1}:" dir out=""
  while [ -n "$rest" ]; do
    dir="${rest%%:*}"; rest="${rest#*:}"
    case "$dir" in /*) [ -n "$out" ] && out="${out}:${dir}" || out="$dir" ;; esac
  done
  printf '%s\n' "$out"
}
find_abs_in_path() {
  local name="$1" rest="${2}:" dir
  while [ -n "$rest" ]; do
    dir="${rest%%:*}"; rest="${rest#*:}"
    case "$dir" in /*) [ -f "$dir/$name" ] && [ -x "$dir/$name" ] && { printf '%s\n' "$dir/$name"; return 0; } ;; esac
  done
  return 1
}
path_has_dir() {
  local target="$1" rest="${2}:" dir t_res d_res
  t_res="$(cd -P "$target" 2>/dev/null && pwd -P || printf '%s' "$target")"
  while [ -n "$rest" ]; do
    dir="${rest%%:*}"; rest="${rest#*:}"
    case "$dir" in /*)
      [ "$dir" = "$target" ] && return 0
      d_res="$(cd -P "$dir" 2>/dev/null && pwd -P || true)"
      [ -n "$d_res" ] && [ "$d_res" = "$t_res" ] && return 0 ;;
    esac
  done
  return 1
}
prepend_path() {
  if [ -z "$2" ]; then printf '%s\n' "$1"
  elif path_has_dir "$1" "$2"; then printf '%s\n' "$2"
  else printf '%s:%s\n' "$1" "$2"; fi
}
is_interactive() { [ "$NON_INTERACTIVE" -eq 0 ] && [ -z "${CI:-}" ] && [ -t 0 ] && [ -t 1 ]; }

foreign_guidance() {
  local cand="$1" resolved line=""
  resolved="$(resolve_path "$cand" 2>/dev/null || printf '%s' "$cand")"
  [ -r "$cand" ] && IFS= read -r line < "$cand" 2>/dev/null || true
  err "Existing non-uv gflow found at: $cand"
  case "${cand}|${resolved}|${line}" in
    *pipx*) err "Manage with: pipx upgrade gflow-cli (or pipx uninstall gflow-cli before using uv)." ;;
    *Homebrew*|*linuxbrew*|*Cellar*) err "Manage via Homebrew before installing with uv." ;;
    *.venv*|*/venv/*|*site-packages*|*conda*|*pyenv*) err "Manage in its Python environment (python -m pip install --upgrade gflow-cli)." ;;
    *) err "Upgrade via its package manager or remove from PATH before running: uv tool install gflow-cli" ;;
  esac
  exit 11
}

detect_uv_asset() {
  local os arch libc="gnu"
  os="$(uname -s 2>/dev/null || true)"; arch="$(uname -m 2>/dev/null || true)"
  if [ "$os" = "Linux" ] && { (ldd --version 2>&1 || true) | grep -qi musl || ls /lib/ld-musl-*.so.1 >/dev/null 2>&1; }; then libc="musl"; fi
  case "${os}:${arch}:${libc}" in
    Darwin:arm64:*|Darwin:aarch64:*) UV_ASSET="uv-aarch64-apple-darwin.tar.gz"; UV_SHA256="9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1" ;;
    Darwin:x86_64:*|Darwin:amd64:*) UV_ASSET="uv-x86_64-apple-darwin.tar.gz"; UV_SHA256="07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45" ;;
    Linux:x86_64:gnu|Linux:amd64:gnu) UV_ASSET="uv-x86_64-unknown-linux-gnu.tar.gz"; UV_SHA256="5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9" ;;
    Linux:x86_64:musl|Linux:amd64:musl) UV_ASSET="uv-x86_64-unknown-linux-musl.tar.gz"; UV_SHA256="faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08" ;;
    Linux:aarch64:gnu|Linux:arm64:gnu) UV_ASSET="uv-aarch64-unknown-linux-gnu.tar.gz"; UV_SHA256="8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef" ;;
    Linux:aarch64:musl|Linux:arm64:musl) UV_ASSET="uv-aarch64-unknown-linux-musl.tar.gz"; UV_SHA256="b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c" ;;
    *) die "Unsupported platform (${os:-unknown}/${arch:-unknown}). Install uv manually, then run: uv tool install gflow-cli" ;;
  esac
}

sha256_file() {
  local out=""
  if find_abs_in_path sha256sum "$SAFE_PATH" >/dev/null 2>&1; then out="$(sha256sum "$1")" || return 1
  elif find_abs_in_path shasum "$SAFE_PATH" >/dev/null 2>&1; then out="$(shasum -a 256 "$1")" || return 1
  else die "No sha256sum or shasum found; cannot verify uv archive. Install uv manually, then run: uv tool install gflow-cli"; fi
  out="${out%%[[:space:]]*}"
  find_abs_in_path tr "$SAFE_PATH" >/dev/null 2>&1 && out="$(printf '%s' "$out" | tr 'A-F' 'a-f')"
  printf '%s\n' "$out"
}

bootstrap_uv() {
  [ ! -e "$UV_INSTALL_DIR/uv" ] && [ ! -L "$UV_INSTALL_DIR/uv" ] || die "$UV_INSTALL_DIR/uv already exists. Check its permissions."
  detect_uv_asset
  local url="${UV_BASE_URL}/${UV_ASSET}" archive="$TMP_WORK/${UV_ASSET}" extract="$TMP_WORK/uv-extract"
  local actual stem="${UV_ASSET%.tar.gz}" src_uv=""
  case "$UV_INSTALL_DIR" in /*) ;; *) die "Invalid UV_INSTALL_DIR: $UV_INSTALL_DIR" ;; esac
  if find_abs_in_path curl "$SAFE_PATH" >/dev/null 2>&1; then
    curl --proto '=https' --tlsv1.2 -fsSL --connect-timeout 15 --max-time 120 --retry 2 --retry-delay 2 -o "$archive" "$url" \
      || die "Failed to download ${url}. Install uv manually, then run: uv tool install gflow-cli"
  elif find_abs_in_path wget "$SAFE_PATH" >/dev/null 2>&1; then
    wget --https-only --secure-protocol=TLSv1_2 --timeout=15 --tries=3 -qO "$archive" "$url" \
      || die "Failed to download ${url}. Install uv manually, then run: uv tool install gflow-cli"
  else die "Neither curl nor wget found. Install uv manually, then run: uv tool install gflow-cli"; fi
  [ -s "$archive" ] || die "Downloaded uv archive is empty."
  actual="$(sha256_file "$archive")" || die "Failed to compute SHA-256 for uv archive."
  [ "$actual" = "$UV_SHA256" ] || die "SHA-256 checksum mismatch for ${UV_ASSET} (expected ${UV_SHA256}, got ${actual})."
  mkdir -p "$extract" && tar -xzf "$archive" -C "$extract" || die "Failed to extract ${UV_ASSET}."
  if [ -f "$extract/$stem/uv" ] && [ ! -L "$extract/$stem/uv" ]; then src_uv="$extract/$stem/uv"
  elif [ -f "$extract/uv" ] && [ ! -L "$extract/uv" ]; then src_uv="$extract/uv"
  else die "uv binary not found inside ${UV_ASSET}."; fi
  mkdir -p "$UV_INSTALL_DIR" || die "Cannot create $UV_INSTALL_DIR"
  local staged
  staged="$(mktemp "$UV_INSTALL_DIR/.uv.XXXXXX")" || die "Cannot stage uv"
  if ! (cp "$src_uv" "$staged" && chmod 755 "$staged" && ln "$staged" "$UV_INSTALL_DIR/uv"); then
    rm -f "$staged"
    die "Cannot install uv without replacing an existing file"
  fi
  rm -f "$staged"
  UV_BIN="$UV_INSTALL_DIR/uv"
}

read_uv_tool_state() {
  local list line
  TOOL_BIN_DIR="$("$UV_BIN" tool dir --bin 2>/dev/null)" || die "Failed to query uv tool dir."
  case "$TOOL_BIN_DIR" in /*) ;; *) die "Unexpected uv tool dir: $TOOL_BIN_DIR" ;; esac
  UV_GFLOW="$TOOL_BIN_DIR/gflow"
  UV_HAS_GFLOW=0; UV_VERSION_INSTALLED=""; UV_VERSION_SPEC=""; UV_EXTRAS=""; UV_EXTRAS_NOTE=""
  # Older uv has no --show-extras, and uv 0.4.0 has neither flag.
  if ! list="$("$UV_BIN" tool list --show-version-specifiers --show-extras 2>/dev/null)"; then
    UV_EXTRAS_NOTE=' - this uv cannot list extras, so if you use any, run: uv tool install --upgrade "gflow-cli[tts]"'
    list="$("$UV_BIN" tool list --show-version-specifiers 2>/dev/null)" \
      || list="$("$UV_BIN" tool list 2>/dev/null)" || die "Failed to query uv tool list."
  fi
  while read -r line version rest; do
    if [ "$line" = gflow-cli ]; then
      UV_HAS_GFLOW=1; UV_VERSION_INSTALLED="${version#v}"
      case "$rest" in
        *"[required: "*)
          UV_VERSION_SPEC="${rest#*\[required: }"
          UV_VERSION_SPEC="${UV_VERSION_SPEC%%\]*}" ;;
      esac
      case "$rest" in
        *"[extras: "*)
          UV_EXTRAS="${rest#*\[extras: }"
          UV_EXTRAS="${UV_EXTRAS%%\]*}" ;;
      esac
      break
    fi
  done <<EOF
$list
EOF
}

# uv keeps a version constraint on upgrade. '@latest' drops it, along with any extra it does not name.
unpin_command() {
  if [ -z "$UV_EXTRAS" ]; then printf 'uv tool install gflow-cli@latest%s' "$UV_EXTRAS_NOTE"
  else printf 'uv tool install "gflow-cli[%s]@latest"' "${UV_EXTRAS// /}"; fi
}

unpin_hint() {
  [ -z "$UV_VERSION_SPEC" ] || printf ' (if the version constraint %s blocks it, run: %s)' "$UV_VERSION_SPEC" "$(unpin_command)"
}

# Only an exact `==` pin rules every upgrade out; a range can still admit a newer release.
is_exact_pin() {
  case "$1" in
    ==?*) ;;
    *) return 1 ;;
  esac
  case "${1#==}" in
    *[!0-9A-Za-z.+_-]*|'') return 1 ;;
  esac
  return 0
}

verify_launcher() {
  local reported
  reported="$(PATH="$CHILD_PATH" "$UV_GFLOW" --version)" || die "Broken uv tool gflow-cli. Repair manually: uv tool install --reinstall gflow-cli"
  [ -n "$UV_VERSION_INSTALLED" ] && [ "${reported##* }" = "$UV_VERSION_INSTALLED" ] || die "gflow version disagrees with uv tool list"
}

SAFE_PATH="$(sanitize_path "$ORIG_PATH")"; export PATH="$SAFE_PATH"
umask 077
TMP_WORK="$(mktemp -d "${TMPDIR:-/tmp}/gflow-install.XXXXXX")" || die "Failed to create temporary directory."
chmod 700 "$TMP_WORK"
trap cleanup EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
cd "$TMP_WORK"

UV_INSTALL_DIR="${UV_INSTALL_DIR:-${XDG_BIN_HOME:-${HOME:-}/.local/bin}}"
PATH_GFLOW="$(find_abs_in_path gflow "$ORIG_PATH" || true)"
UV_BIN="$(find_abs_in_path uv "$ORIG_PATH" || true)"
if [ -z "$UV_BIN" ]; then
  for cand in "$UV_INSTALL_DIR/uv" "${HOME:-}/.local/bin/uv" "${HOME:-}/.cargo/bin/uv"; do
    case "$cand" in /*) [ -f "$cand" ] && [ -x "$cand" ] && { UV_BIN="$cand"; break; } ;; esac
  done
fi
[ -z "$UV_BIN" ] && [ -n "$PATH_GFLOW" ] && foreign_guidance "$PATH_GFLOW"

WAS_EXISTING=0
[ -z "$UV_BIN" ] && bootstrap_uv
read_uv_tool_state
if [ "$UV_HAS_GFLOW" -eq 0 ]; then
  [ -n "$PATH_GFLOW" ] && foreign_guidance "$PATH_GFLOW"
  [ -e "$UV_GFLOW" ] && die "Unowned executable at $UV_GFLOW; inspect or remove it before running: uv tool install gflow-cli"
  "$UV_BIN" tool install gflow-cli || die "uv tool install gflow-cli failed."
  read_uv_tool_state
  [ "$UV_HAS_GFLOW" -eq 1 ] && [ -f "$UV_GFLOW" ] && [ -x "$UV_GFLOW" ] || die "gflow launcher missing after install ($UV_GFLOW)."
else
  WAS_EXISTING=1
  [ -f "$UV_GFLOW" ] && [ -x "$UV_GFLOW" ] || die "Broken uv tool gflow-cli (missing $UV_GFLOW). Repair manually: uv tool install --reinstall gflow-cli"
  [ -n "$PATH_GFLOW" ] && [ "$(resolve_path "$PATH_GFLOW" || true)" != "$(resolve_path "$UV_GFLOW" || true)" ] \
    && die "Conflicting gflow on PATH ($PATH_GFLOW) shadows uv tool ($UV_GFLOW). Resolve PATH conflict first."
fi

UV_DIR="$(dirname "$UV_BIN")"
CHILD_PATH="$TOOL_BIN_DIR:$UV_DIR:$SAFE_PATH"
verify_launcher

if PATH="$CHILD_PATH" "$UV_GFLOW" setup --help >/dev/null 2>&1; then
  [ "$WAS_EXISTING" -eq 1 ] && printf 'gflow-cli is already installed via uv (update anytime with: gflow update)\n'
elif [ "$?" -ne 2 ]; then die "Setup check failed. Inspect gflow config list --show-origin before retrying."
elif [ "$WAS_EXISTING" -eq 0 ]; then die "Installed gflow does not support 'gflow setup'. Try: uv tool upgrade gflow-cli"
elif is_exact_pin "$UV_VERSION_SPEC"; then
  die "Installed gflow-cli is pinned to $UV_VERSION_SPEC, so 'gflow setup' is unavailable. Remove the pin and reinstall: $(unpin_command)"
elif is_interactive; then
  printf "Installed gflow-cli lacks 'gflow setup'. Upgrade with 'uv tool upgrade gflow-cli'? [y/N]: "
  IFS= read -r reply || exit 130
  case "$reply" in
    [yY]|[yY][eE][sS])
      "$UV_BIN" tool upgrade gflow-cli || die "uv tool upgrade gflow-cli failed."
      read_uv_tool_state; CHILD_PATH="$TOOL_BIN_DIR:$UV_DIR:$SAFE_PATH"
      verify_launcher
      [ -f "$UV_GFLOW" ] && [ -x "$UV_GFLOW" ] && PATH="$CHILD_PATH" "$UV_GFLOW" setup --help >/dev/null 2>&1 \
        || die "Upgraded gflow still lacks 'gflow setup'. Run manually: uv tool upgrade gflow-cli$(unpin_hint)" ;;
    *) die "Keeping existing gflow-cli. Upgrade later with: uv tool upgrade gflow-cli$(unpin_hint)" ;;
  esac
else die "Installed gflow-cli lacks 'gflow setup'. Upgrade manually: uv tool upgrade gflow-cli$(unpin_hint)"
fi

MISSING_PATH=""
for d in "$TOOL_BIN_DIR" "$UV_DIR"; do path_has_dir "$d" "$ORIG_PATH" || MISSING_PATH="$(prepend_path "$d" "$MISSING_PATH")"; done
[ -n "$MISSING_PATH" ] && printf 'PATH note: add %s to your PATH:\n  Current shell: export PATH="%s:$PATH"\n  Next terminal: add that line to ~/.zshrc (macOS) or ~/.bashrc (Linux)\n' "$MISSING_PATH" "$MISSING_PATH"

rc=0
if [ "$NON_INTERACTIVE" -eq 1 ]; then PATH="$CHILD_PATH" "$UV_GFLOW" setup --non-interactive || rc=$?
else PATH="$CHILD_PATH" "$UV_GFLOW" setup || rc=$?; fi
exit "$rc"
