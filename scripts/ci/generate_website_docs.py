"""Deterministically generate the anonymized ``website/docs/`` mkdocs mirror
from canonical ``docs/`` (+ root ``KNOWN_ISSUES.md``).

The mirror had drifted silently for months (PR #362 shipped a PII leak; content
lagged canonical for whole releases) because it was hand-synced. This makes the
transform DATA: one anonymization map, one generator, and a ``--check`` mode CI
can run so a canonical doc change that was never mirrored — or a botched
anonymization — fails the build instead of shipping stale/leaky.

The anonymization map here is the sibling of the FORBIDDEN patterns in
``check_website_docs_pii.py``: this produces clean output, that proves it clean.
Keep the two in sync.

Usage:
    python scripts/ci/generate_website_docs.py           # write the mirror
    python scripts/ci/generate_website_docs.py --check    # CI: fail on any drift
"""

from __future__ import annotations

import posixpath
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

_REPO = Path(__file__).resolve().parents[2]
_DOCS = _REPO / "docs"
_WEB = _REPO / "website" / "docs"

# Pages authored directly for the site (nav landing/onboarding) — NOT mirrors of
# canonical, so never regenerated or diffed. `index.md` has a canonical namesake
# (`docs/INDEX.md`, the routing index -- note the casing; there is no lowercase
# `docs/index.md`, and this set short-circuits before any filesystem lookup, so the
# difference never mattered on a case-insensitive dev box) but the site's is a
# distinct intro page.
WEBSITE_ONLY = {
    "index.md",
    "agents.md",
    "installation.md",
    "onboarding.md",
    "onboarding-mockup.html",
}

# Ordered token substitutions (regex, replacement), applied to every generated
# file AFTER any per-file override below. Mirrors check_website_docs_pii.py's
# FORBIDDEN set: profile dir before the OS-username rule; the real email and
# real name before anything that could partial-match them; the public handle
# `ffroliva` in repo URLs / APP_AUTHOR is deliberately never touched.
TOKEN_SUBS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"profile_ffroliva"), "profile_your-name"),
    (re.compile(r"ffroliva@gmail\.com"), "your.name@gmail.com"),
    (re.compile(r"flavio\.oliva", re.IGNORECASE), "your.name"),
    (re.compile(r"flavio", re.IGNORECASE), "your.name"),
    (re.compile(r"denon82"), "my-profile"),
    (re.compile(r"\bffrol\b"), "your-user"),
)

# Per-file semantic rewrites (literal old → new), applied on the CANONICAL text
# BEFORE the token pass. Used where a token swap would be wrong — e.g. the
# maintainer's email in SECURITY's reporting table becomes actionable GitHub
# private-reporting steps, not a placeholder address.
FILE_OVERRIDES: dict[str, tuple[tuple[str, str], ...]] = {
    # The privacy notice must name its controller; the site names the public handle, not
    # the private name the token pass would otherwise mangle into "your.name Oliva".
    "TELEMETRY.md": (
        (
            "The data controller is the gflow-cli maintainer (Flavio Oliva);",
            "The data controller is the gflow-cli maintainer (GitHub: ffroliva);",
        ),
    ),
    "SECURITY.md": (
        (
            "| **Security vulnerability** (RCE, auth bypass, secret leak in logs/output) | "
            "Email <ffroliva@gmail.com> with `gflow-cli SECURITY` in the subject. **Do not** "
            "open a public GitHub issue. PGP key available on request. |",
            "| **Security vulnerability** (RCE, auth bypass, secret leak in logs/output) | "
            "Report privately via GitHub's [private vulnerability reporting]"
            "(https://github.com/ffroliva/gflow-cli/security/advisories/new) form. **Do not** "
            "open a public GitHub issue. |",
        ),
        (
            "| **Suspected supply-chain compromise** | Email + open a private GitHub "
            "Security Advisory at "
            "<https://github.com/ffroliva/gflow-cli/security/advisories/new>. |",
            "| **Suspected supply-chain compromise** | Open a private GitHub "
            "Security Advisory at "
            "<https://github.com/ffroliva/gflow-cli/security/advisories/new>. |",
        ),
    ),
}


def _source_for(dest_name: str) -> Path | None:
    """Resolve the canonical source for a mirrored file (``docs/`` first, then
    repo root for ``KNOWN_ISSUES.md``). Returns None for bespoke/site-only files."""
    if dest_name in WEBSITE_ONLY:
        return None
    in_docs = _DOCS / dest_name
    if in_docs.is_file():
        return in_docs
    in_root = _REPO / dest_name
    if in_root.is_file():
        return in_root
    return None


_FENCE = re.compile(r"^[ \t>]*(`{3,}|~{3,})(.*)")
_MD_ESCAPE = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")
_TITLE = r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\((?:\\.|[^()\\])*\))'
_DEST_PART = r"(?:<((?:[^>\n\\]|\\.)+)>|((?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))+))"
_DESTINATION = re.compile(rf"\(\s*{_DEST_PART}(?:\s+{_TITLE})?\s*\)")
_REF_DEF = re.compile(
    rf"(?m)^[ \t]{{0,3}}\[(?![ \t]*\])(?:[^\]\n\\]|\\[^\n])+\]:[ \t]*(?:\r?\n[ \t]*)?"
    rf"(?:<((?:[^>\n\\]|\\.)+)>|((?:[^\s\\]|\\.)+))(?:[ \t]+{_TITLE})?[ \t]*(?=$|\r?\n)"
)


def _unescape_md(value: str) -> str:
    return _MD_ESCAPE.sub(r"\1", value)


def _mask_inline_code(text: str) -> str:
    """Replace inline code spans with spaces while respecting backslash-escaped backticks."""
    out = list(text)
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch != "`":
            i += 1
            continue
        run_end = i
        while run_end < n and text[run_end] == "`":
            run_end += 1
        tick_len = run_end - i
        j = run_end
        close_end = -1
        while j < n:
            if text[j] == "\n":
                # CommonMark code spans cannot cross blank lines.
                rest = text[j + 1 :]
                if rest.startswith("\n") or re.match(r"[ \t]+\n", rest):
                    break
            if text[j] == "`":
                c_end = j
                while c_end < n and text[c_end] == "`":
                    c_end += 1
                if c_end - j == tick_len:
                    close_end = c_end
                    break
                j = c_end
                continue
            j += 1
        if close_end > 0:
            for k in range(i, close_end):
                if out[k] != "\n":
                    out[k] = " "
            i = close_end
        else:
            i = run_end
    return "".join(out)


def _mask_code(text: str) -> str:
    """Hide code without shifting the positions of link destinations in the source."""
    lines = []
    fence = ""
    for line in text.splitlines(keepends=True):
        marker = _FENCE.match(line)
        inside = bool(fence)
        if marker:
            run, info = marker.groups()
            if fence and run.startswith(fence) and not info.strip():
                fence = ""
            elif not fence and (run.startswith("~") or "`" not in info):
                fence = run
        lines.append(re.sub(r"[^\n]", " ", line) if inside or fence else line)
    return _mask_inline_code("".join(lines))


def _is_relative_target(target: str) -> bool:
    return not target.startswith("/") and not urlsplit(target).scheme


def _relative_links(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield (start, end, target) for inline links, linked images, and reference definitions."""
    prose = _mask_code(text)
    tokens: list[tuple[int, int, str, int | None, int | None]] = []
    for match in _REF_DEF.finditer(prose):
        group = 1 if match[1] is not None else 2
        s, e = match.span(group)
        tokens.append((match.start(), match.end(), "ref", s, e))
    for match in re.finditer(r"\\[^\n]|\[|\]|\n[ \t]*\n", prose):
        tokens.append((match.start(), match.end(), match[0], None, None))
    tokens.sort(key=lambda item: item[0])

    depth = 0
    cursor = 0
    for tok_start, tok_end, kind, ref_s, ref_e in tokens:
        if tok_start < cursor:
            continue
        if kind == "ref":
            assert ref_s is not None and ref_e is not None
            target = text[ref_s:ref_e]
            if _is_relative_target(target):
                yield ref_s, ref_e, target
            cursor = tok_end
            depth = 0
        elif kind == "[":
            depth += 1
        elif kind.startswith("\n"):
            depth = 0
        elif kind == "]" and depth:
            depth -= 1
            match = _DESTINATION.match(prose, tok_end)
            if match:
                dest_start, dest_end = match.span(1 if match[1] is not None else 2)
                target = text[dest_start:dest_end]
                if _is_relative_target(target):
                    yield dest_start, dest_end, target
                cursor = match.end()


def _site_files() -> set[str]:
    # URLs are case-sensitive even on Windows (docs/INDEX.md and the bespoke index.md).
    return {p.relative_to(_WEB).as_posix() for p in _WEB.rglob("*") if p.is_file()}


def _site_link(target: str, source_dir: Path, dest_dir: Path, published: dict[Path, Path]) -> str:
    url = urlsplit(target)
    site_path = url.path
    if site_path:
        decoded_path = unquote(_unescape_md(site_path))
        canonical = (source_dir / decoded_path).resolve()
        destination = published.get(canonical)
        if destination is not None:
            site_path = quote(posixpath.relpath(destination.as_posix(), dest_dir.as_posix()))
        elif canonical.exists():
            if not canonical.is_relative_to(_REPO):
                return target
            kind = "tree" if canonical.is_dir() else "blob"
            path = quote(canonical.relative_to(_REPO).as_posix())
            suffix = target.removeprefix(url.path)  # Keep GitHub's query and fragment verbatim.
            return f"https://github.com/ffroliva/gflow-cli/{kind}/main/{path}{suffix}"
        elif (dest_dir / decoded_path).resolve() not in published:
            return target  # Leave the unresolved destination intact for --check.
    return url._replace(path=site_path, fragment=re.sub("-{2,}", "-", url.fragment)).geturl()


def render(dest_name: str, source_text: str) -> str:
    """Apply per-file overrides, resolve published links, then anonymize."""
    text = source_text
    for old, new in FILE_OVERRIDES.get(dest_name, ()):
        if old not in text:
            msg = f"{dest_name}: override target not found (canonical changed?): {old[:60]!r}"
            raise ValueError(msg)
        text = text.replace(old, new)
    source = _source_for(dest_name) or _DOCS / dest_name
    dest_dir = (_WEB / dest_name).parent
    published: dict[Path, Path] = {}
    for name in _site_files():
        destination = _WEB / name
        published[destination] = destination
        if canonical := _source_for(name):
            published[canonical] = destination
    pieces = []
    previous = 0
    for start, end, target in _relative_links(text):
        pieces.append(text[previous:start])
        pieces.append(_site_link(target, source.parent, dest_dir, published))
        previous = end
    pieces.append(text[previous:])
    text = "".join(pieces)
    for pattern, repl in TOKEN_SUBS:
        text = pattern.sub(repl, text)
    return text


def _mirrored_targets() -> list[Path]:
    """Every published mirror file (existing website/docs entry with a canonical
    source), excluding bespoke site pages."""
    targets: list[Path] = []
    for path in sorted(_WEB.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".md", ".html"):
            continue
        if _source_for(path.relative_to(_WEB).as_posix()) is not None:
            targets.append(path)
    return targets


def _nav_orphans() -> list[str]:
    """Published `.md` pages that `mkdocs.yml` never lists in `nav:`.

    An orphan still builds and deploys, but nothing links to it — it exists on
    the site only for whoever guesses the URL. Mirroring a doc and wiring it
    into the nav are two separate acts, and the mirror check only ever caught
    the first, so a new page could ship invisible.

    Substring match against the whole `nav:` block: entries are `File: NAME.md`
    and nesting depth does not matter, so this stays true no matter how the nav
    is reorganized. Requires no YAML parser (mkdocs' own `!!python/name:` tags
    make it non-trivial to parse anyway).
    """
    mkdocs = _REPO / "website" / "mkdocs.yml"
    if not mkdocs.exists():
        return []
    text = mkdocs.read_text(encoding="utf-8")
    nav = text[text.index("nav:") :] if "nav:" in text else ""
    return sorted(p.name for p in _WEB.glob("*.md") if p.name not in nav and p.name != "index.md")


def _unresolved_relative_links() -> Iterator[str]:
    site_files = _site_files()
    for page in sorted(_WEB.rglob("*.md")):
        text = page.read_text(encoding="utf-8")
        for start, _, target in _relative_links(text):
            path = unquote(_unescape_md(urlsplit(target).path))
            parent = page.parent.relative_to(_WEB).as_posix()
            if path and posixpath.normpath(posixpath.join(parent, path)) not in site_files:
                line = text.count("\n", 0, start) + 1
                yield f"UNRESOLVED-LINK: {page.relative_to(_REPO).as_posix()}:{line}: {target}"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    drift: list[str] = []
    written = 0
    for dest in _mirrored_targets():
        name = dest.relative_to(_WEB).as_posix()
        source = _source_for(name)
        assert source is not None  # _mirrored_targets guarantees it
        rendered = render(name, source.read_text(encoding="utf-8"))
        current = dest.read_text(encoding="utf-8")
        if rendered == current:
            continue
        if check:
            drift.append(dest.relative_to(_REPO).as_posix())
        else:
            dest.write_text(rendered, encoding="utf-8", newline="\n")
            written += 1

    if check:
        orphans = _nav_orphans()
        unresolved = list(_unresolved_relative_links())
        if drift or orphans or unresolved:
            if drift:
                print("website/docs mirror is stale — regenerate with:")
                print("  python scripts/ci/generate_website_docs.py")
                for d in drift:
                    print(f"  DRIFT: {d}")
            for o in orphans:
                print(f"  NAV-ORPHAN: {o} is published but absent from website/mkdocs.yml nav")
            for problem in unresolved:
                print(problem)
            return 1
        print(f"website/docs mirror in sync ({len(_mirrored_targets())} files), nav complete.")
        return 0
    print(f"Regenerated {written} website/docs file(s) from canonical.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
