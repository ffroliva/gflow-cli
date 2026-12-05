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
    python scripts/ci/generate_website_docs.py --check    # CI: check drift, orphans, links
"""

from __future__ import annotations

import html
import posixpath
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

_REPO = Path(__file__).resolve().parents[2]
_DOCS = _REPO / "docs"
_WEB = _REPO / "website" / "docs"
_GITHUB_REPO = "https://github.com/ffroliva/gflow-cli"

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


_THEMATIC = re.compile(r"(?:(-[ \t]*){3,}|(\*[ \t]*){3,}|(_[ \t]*){3,})$")
_SETEXT = re.compile(r"(?:=+|-+)[ \t]*$")
_ATX = re.compile(r"#{1,6}(?:[ \t]|$)")
_FENCE_OPEN = re.compile(r"(`{3,}|~{3,})(.*)")
_FENCE_CLOSE = re.compile(r"(`{3,}|~{3,})[ \t]*$")
_LIST_MARKER = re.compile(r"([-*+]|\d{1,9}[.)])(?:([ \t]+)|$)")
_HTML_BLOCK_1 = re.compile(r"<(?:pre|script|style|textarea)(?:[ \t>]|$)", re.IGNORECASE)
_HTML_BLOCK_1_END = re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE)
_HTML_COMMENT_OPEN = re.compile(r"<!--")
_HTML_COMMENT_END = re.compile(r"-->")
_HTML_BLOCK_6 = re.compile(
    r"</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup"
    r"|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|frameset"
    r"|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|noframes|ol"
    r"|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr"
    r"|track|ul)(?:[\s/>]|$)",
    re.IGNORECASE,
)
_MD_UNESCAPE = re.compile(
    r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])"
    r"|(&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});)"
)
_TITLE = r'(?:"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\((?:\\.|[^()\\])*\))'
_DEST_TAIL = re.compile(rf"(?:\s+{_TITLE})?\s*\)")
_REF_DEF = re.compile(
    rf"[ \t]{{0,3}}\[(?![ \t]*\])(?:[^\[\]\\]|\\[^\n]){{1,999}}\]:[ \t]*(?:\n[ \t]*)?"
    rf"(?:<((?:[^<>\n\\]|\\.)*)>|((?:[^\s\\]|\\.)+))"
    rf"(?:(?:[ \t]+|[ \t]*\n[ \t]*){_TITLE})?[ \t]*(?=$|\n)"
)
_AUTOLINK_OR_HTML = re.compile(
    r"<(?:[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*|!--[\s\S]*?--|"
    r"/?[A-Za-z][A-Za-z0-9-]*"
    r"(?:\s+[^\s\"'>/=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*\s*/?)>"
)
_LINK_TOK = re.compile(r"\\[^\n]|!\[|\[|\]")
_DEST_OPEN = re.compile(r"\]\(\s*$")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def _unescape_md(value: str) -> str:
    return _MD_UNESCAPE.sub(
        lambda m: m[1] if m[1] is not None else html.unescape(m[2]),
        value,
    )


@dataclass
class _Container:
    kind: str  # "bq" or "list"
    width: int = 0
    empty: bool = False


@dataclass
class _LineCursor:
    line: str
    idx: int = 0
    col: int = 0
    pad: int = 0

    def peek_indent(self) -> tuple[int, int]:
        """Return (leading whitespace columns, char index of first non-whitespace char)."""
        cols = self.pad
        i = self.idx
        c = self.col + self.pad
        n = len(self.line)
        while i < n:
            ch = self.line[i]
            if ch == " ":
                cols += 1
                c += 1
            elif ch == "\t":
                step = 4 - (c % 4)
                cols += step
                c += step
            else:
                break
            i += 1
        return cols, i

    def is_blank(self) -> bool:
        _, i = self.peek_indent()
        return i >= len(self.line)

    def consume_cols(self, count: int) -> None:
        """Advance across ``count`` indentation columns, expanding tabs into virtual spaces."""
        rem = count
        if self.pad:
            take = min(self.pad, rem)
            self.pad -= take
            self.col += take
            rem -= take
        n = len(self.line)
        while rem > 0 and self.idx < n:
            rem -= self._step_col(rem)

    def _step_col(self, rem: int) -> int:
        ch = self.line[self.idx]
        if ch == " ":
            self.idx += 1
            self.col += 1
            return 1
        if ch == "\t":
            step = 4 - (self.col % 4)
            self.idx += 1
            take = min(step, rem)
            self.col += take
            self.pad = step - take
            return take
        return rem

    def consume_chars(self, count: int) -> None:
        self.pad = 0
        self.idx += count
        self.col += count


def _consume_bq(cur: _LineCursor) -> bool:
    indent, nonws = cur.peek_indent()
    if indent >= 4 or nonws >= len(cur.line) or cur.line[nonws] != ">":
        return False
    cur.consume_cols(indent)
    cur.consume_chars(1)
    if cur.peek_indent()[0] > 0:
        cur.consume_cols(1)
    return True


def _match_containers(cur: _LineCursor, containers: list[_Container]) -> int:
    matched = 0
    for cont in containers:
        if cont.kind == "bq":
            if not _consume_bq(cur):
                break
            matched += 1
            continue
        indent, nonws = cur.peek_indent()
        if nonws >= len(cur.line):
            matched += 1
            continue
        if indent < cont.width:
            break
        cur.consume_cols(cont.width)
        matched += 1
    return matched


def _list_marker_allowed(marker: str, is_empty: bool, interrupting_para: bool) -> bool:
    if not interrupting_para:
        return True
    if is_empty:
        return False
    return not marker[0].isdigit() or marker[:-1] == "1"


def _try_open_list(cur: _LineCursor, interrupting_para: bool) -> _Container | None:
    indent, nonws = cur.peek_indent()
    if indent >= 4 or nonws >= len(cur.line):
        return None
    rest = cur.line[nonws:]
    if _THEMATIC.match(rest):
        return None
    m = _LIST_MARKER.match(rest)
    if not m:
        return None
    marker = m.group(1)
    is_empty = nonws + m.end() >= len(cur.line)
    if not _list_marker_allowed(marker, is_empty, interrupting_para):
        return None
    cur.consume_cols(indent)
    cur.consume_chars(len(marker))
    if is_empty:
        return _Container("list", width=indent + len(marker) + 1, empty=True)
    ws_cols, _ = cur.peek_indent()
    use_cols = 1 if ws_cols >= 5 else ws_cols
    cur.consume_cols(use_cols)
    return _Container("list", width=indent + len(marker) + use_cols, empty=False)


def _opens_fence(rest: str) -> str:
    fm = _FENCE_OPEN.match(rest)
    if not fm:
        return ""
    run, info = fm.groups()
    return run if run[0] == "~" or "`" not in info else ""


def _html_block_end(rest: str) -> re.Pattern[str] | None:
    if _HTML_BLOCK_1.match(rest):
        return _HTML_BLOCK_1_END
    if _HTML_COMMENT_OPEN.match(rest):
        return _HTML_COMMENT_END
    return None


def _is_block_interrupt(cur: _LineCursor, interrupting_para: bool) -> bool:
    indent, nonws = cur.peek_indent()
    if indent >= 4 or nonws >= len(cur.line):
        return False
    rest = cur.line[nonws:]
    if rest[0] == ">" or _ATX.match(rest) or _THEMATIC.match(rest) or _opens_fence(rest):
        return True
    if _html_block_end(rest) is not None or _HTML_BLOCK_6.match(rest):
        return True
    m = _LIST_MARKER.match(rest)
    if not m:
        return False
    return _list_marker_allowed(m.group(1), nonws + m.end() >= len(cur.line), interrupting_para)


def _is_only_ref_defs(text: str, spans: list[tuple[int, int]]) -> bool:
    if not spans:
        return False
    block = "\n".join(text[s:e] for s, e in spans)
    pos = 0
    n = len(block)
    while pos < n:
        m = _REF_DEF.match(block, pos)
        if not m:
            return False
        pos = m.end()
        if pos < n and block[pos] == "\n":
            pos += 1
    return True


@dataclass
class _BlockParser:
    text: str
    blocks: list[tuple[str, list[tuple[int, int]]]] = field(default_factory=list)
    containers: list[_Container] = field(default_factory=list)
    fence: tuple[str, int] | None = None
    html_end: tuple[re.Pattern[str] | None, int] | None = None
    para: list[tuple[int, int]] = field(default_factory=list)

    def _flush_para(self) -> None:
        if self.para:
            self.blocks.append(("para", list(self.para)))
            self.para.clear()

    def _handle_blank(self, matched: int) -> None:
        del self.containers[matched:]
        if self.fence and self.fence[1] > len(self.containers):
            self.fence = None
        if self.html_end and (self.html_end[0] is None or self.html_end[1] > len(self.containers)):
            self.html_end = None
        self._flush_para()
        while self.containers and self.containers[-1].kind == "list" and self.containers[-1].empty:
            self.containers.pop()

    def _handle_active_html(self, cur: _LineCursor, matched: int) -> bool:
        if self.html_end is None:
            return False
        end_pat, depth = self.html_end
        if matched < depth:
            del self.containers[matched:]
            self.html_end = None
            return False
        if end_pat is not None and end_pat.search(cur.line[cur.idx :]):
            self.html_end = None
        return True

    def _handle_active_fence(self, cur: _LineCursor, matched: int) -> bool:
        if self.fence is None:
            return False
        marker, depth = self.fence
        if matched < depth:
            del self.containers[matched:]
            self.fence = None
            return False
        indent, nonws = cur.peek_indent()
        if indent < 4:
            cm = _FENCE_CLOSE.match(cur.line[nonws:])
            if cm and cm.group(1).startswith(marker):
                self.fence = None
        return True

    def _open_containers(self, cur: _LineCursor, in_para: bool) -> bool:
        opened = False
        while True:
            if _consume_bq(cur):
                new_c: _Container | None = _Container("bq")
            else:
                new_c = _try_open_list(cur, interrupting_para=in_para)
            if new_c is None:
                return opened
            self._flush_para()
            in_para = False
            for c in self.containers:
                c.empty = False
            self.containers.append(new_c)
            opened = True

    def _handle_leaf(self, cur: _LineCursor, line_start: int, end_off: int, in_para: bool) -> None:
        indent, nonws = cur.peek_indent()
        rest = cur.line[nonws:]
        if indent < 4 and self._handle_unindented_leaf(rest, line_start + nonws, end_off, in_para):
            return
        if not in_para and indent >= 4:
            self._flush_para()
            return
        self.para.append((line_start + cur.idx, end_off))

    def _handle_unindented_leaf(
        self, rest: str, abs_nonws: int, end_off: int, in_para: bool
    ) -> bool:
        if in_para and _SETEXT.match(rest):
            self._flush_para()
            return True
        if run := _opens_fence(rest):
            self._flush_para()
            self.fence = (run, len(self.containers))
            return True
        if (end_pat := _html_block_end(rest)) is not None or _HTML_BLOCK_6.match(rest):
            self._flush_para()
            if end_pat is None or not end_pat.search(rest):
                self.html_end = (end_pat, len(self.containers))
            return True
        if _THEMATIC.match(rest):
            self._flush_para()
            return True
        if _ATX.match(rest):
            self._flush_para()
            self.blocks.append(("heading", [(abs_nonws, end_off)]))
            return True
        return False

    def feed(self, raw: str, line_start: int) -> None:
        stripped = raw.rstrip("\r\n")
        end_off = line_start + len(stripped)
        cur = _LineCursor(stripped)
        matched = _match_containers(cur, self.containers)
        if cur.is_blank():
            self._handle_blank(matched)
            return
        if self._handle_active_html(cur, matched) or self._handle_active_fence(cur, matched):
            return
        in_para = bool(self.para) and not _is_only_ref_defs(self.text, self.para)
        if matched < len(self.containers):
            replacing_list = self.containers[matched].kind == "list"
            if in_para and not _is_block_interrupt(cur, interrupting_para=not replacing_list):
                self.para.append((line_start + cur.idx, end_off))
                return
            self._flush_para()
            del self.containers[matched:]
            in_para = False
        if self._open_containers(cur, in_para):
            in_para = False
            if cur.is_blank():
                return
        for c in self.containers:
            c.empty = False
        self._handle_leaf(cur, line_start, end_off, in_para)

    def extract(self) -> list[tuple[str, list[tuple[int, int]]]]:
        offset = 0
        for raw in self.text.splitlines(keepends=True):
            self.feed(raw, offset)
            offset += len(raw)
        self._flush_para()
        return self.blocks


def _find_code_span_end(block: str, start: int, tick_len: int) -> int:
    j = start
    n = len(block)
    while j < n:
        if block[j] == "`":
            c_end = j
            while c_end < n and block[c_end] == "`":
                c_end += 1
            if c_end - j == tick_len:
                return c_end
            j = c_end
            continue
        j += 1
    return -1


def _blank_span(out: list[str], start: int, end: int) -> None:
    for k in range(start, end):
        if out[k] != "\n":
            out[k] = " "


def _mask_code_span(block: str, out: list[str], start: int) -> int:
    n = len(block)
    run_end = start
    while run_end < n and block[run_end] == "`":
        run_end += 1
    close_end = _find_code_span_end(block, run_end, run_end - start)
    if close_end > 0:
        _blank_span(out, start, close_end)
        return close_end
    return run_end


def _mask_inline_code_and_html(block: str) -> str:
    """Replace inline code spans and autolinks/HTML tags with spaces without shifting indices."""
    out = list(block)
    i = 0
    n = len(block)
    while i < n:
        ch = block[i]
        if ch == "\\":
            i += 2
        elif ch == "`":
            i = _mask_code_span(block, out, i)
        elif (
            ch == "<"
            and not _DEST_OPEN.search(block, 0, i)  # `](<dest>)` is a destination, not HTML.
            and (m := _AUTOLINK_OR_HTML.match(block, i))
        ):
            _blank_span(out, i, m.end())
            i = m.end()
        else:
            i += 1
    return "".join(out)


def _parse_angle_dest(prose: str, i: int) -> tuple[int, int, int] | None:
    n = len(prose)
    dest_start = i + 1
    j = dest_start
    while j < n and prose[j] not in "<>\r\n":
        j += 2 if prose[j] == "\\" else 1
    if j >= n or prose[j] != ">":
        return None
    return dest_start, j, j + 1


def _parse_bare_dest(prose: str, i: int) -> tuple[int, int, int] | None:
    n = len(prose)
    dest_start = i
    depth = 0
    while i < n:
        ch = prose[i]
        if ch == "\\" and i + 1 < n:
            i += 2
        elif ch.isspace() or ord(ch) < 32:
            break
        elif ch == "(":
            depth += 1
            i += 1
        elif ch == ")":
            if depth == 0:
                break
            depth -= 1
            i += 1
        else:
            i += 1
    return (dest_start, i, i) if depth == 0 and i > dest_start else None


def _parse_inline_destination(prose: str, pos: int) -> tuple[int, int, int] | None:
    """Parse ``(dest [title])`` starting right after ``]``, handling nested parens."""
    n = len(prose)
    if pos >= n or prose[pos] != "(":
        return None
    i = pos + 1
    while i < n and prose[i].isspace():
        i += 1
    if i >= n:
        return None
    parsed = _parse_angle_dest(prose, i) if prose[i] == "<" else _parse_bare_dest(prose, i)
    if parsed is None:
        return None
    dest_start, dest_end, next_i = parsed
    tail = _DEST_TAIL.match(prose, next_i)
    return (dest_start, dest_end, tail.end()) if tail else None


def _is_relative_target(target: str) -> bool:
    # Regex, not urlsplit: urlsplit raises on a malformed authority such as `https://[x`.
    return bool(target) and not target.startswith("/") and not _SCHEME.match(target)


def _consume_ref_defs(
    block: str, pos_map: list[int], text: str
) -> tuple[int, list[tuple[int, int, str]]]:
    found: list[tuple[int, int, str]] = []
    pos = 0
    n = len(block)
    while pos < n:
        m = _REF_DEF.match(block, pos)
        if not m:
            break
        ds, de = m.span(1 if m[1] is not None else 2)
        if ds < de:
            abs_s, abs_e = pos_map[ds], pos_map[de - 1] + 1
            target = text[abs_s:abs_e]
            if _is_relative_target(target):
                found.append((abs_s, abs_e, target))
        pos = m.end()
        if pos < n and block[pos] == "\n":
            pos += 1
    return pos, found


def _deactivate_outer_links(stack: list[list[bool]]) -> None:
    for entry in stack:
        if not entry[0]:
            entry[1] = False


def _extract_inline_target(
    ds: int, de: int, base: int, pos_map: list[int], text: str
) -> tuple[int, int, str] | None:
    if ds >= de:
        return None
    abs_s, abs_e = pos_map[base + ds], pos_map[base + de - 1] + 1
    target = text[abs_s:abs_e]
    return (abs_s, abs_e, target) if _is_relative_target(target) else None


def _scan_inline_links(
    prose: str, base: int, pos_map: list[int], text: str
) -> Iterator[tuple[int, int, str]]:
    stack: list[list[bool]] = []  # [is_image, active]
    cursor = 0
    for m in _LINK_TOK.finditer(prose):
        ts, te, tok = m.start(), m.end(), m[0]
        if ts < cursor:
            continue
        if tok in ("![", "["):
            stack.append([tok == "![", True])
        elif tok == "]" and stack:
            is_img, active = stack.pop()
            if active and (parsed := _parse_inline_destination(prose, te)) is not None:
                ds, de, tail_end = parsed
                if link := _extract_inline_target(ds, de, base, pos_map, text):
                    yield link
                if not is_img:
                    _deactivate_outer_links(stack)
                cursor = tail_end


def _relative_links(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield (start, end, target) for inline links, linked images, and reference definitions."""
    for kind, spans in _BlockParser(text).extract():
        parts: list[str] = []
        pos_map: list[int] = []
        for idx_s, (s, e) in enumerate(spans):
            if idx_s > 0:
                parts.append("\n")
                pos_map.append(-1)
            parts.append(text[s:e])
            pos_map.extend(range(s, e))
        block = "".join(parts)
        pos = 0
        if kind == "para":
            pos, ref_links = _consume_ref_defs(block, pos_map, text)
            yield from ref_links
        if pos < len(block):
            prose = _mask_inline_code_and_html(block[pos:])
            yield from _scan_inline_links(prose, pos, pos_map, text)


def _site_files() -> set[str]:
    # URLs are case-sensitive even on Windows (docs/INDEX.md and the bespoke index.md).
    return {p.relative_to(_WEB).as_posix() for p in _WEB.rglob("*") if p.is_file()}


def _site_link(target: str, source_dir: Path, dest_dir: Path, published: dict[Path, Path]) -> str:
    decoded = _unescape_md(target)  # Before splitting: `&#47;` holds a '#' that is not a fragment.
    url = urlsplit(decoded)
    site_path = url.path
    if site_path:
        decoded_path = unquote(site_path)
        canonical = (source_dir / decoded_path).resolve()
        destination = published.get(canonical)
        if destination is not None:
            site_path = quote(posixpath.relpath(destination.as_posix(), dest_dir.as_posix()))
        elif canonical.exists():
            if not canonical.is_relative_to(_REPO):
                return target
            kind = "tree" if canonical.is_dir() else "blob"
            path = quote(canonical.relative_to(_REPO).as_posix())
            suffix = decoded.removeprefix(url.path)  # Keep GitHub's query and fragment verbatim.
            # develop: the default branch, which the site deploys from and this script checks.
            return f"{_GITHUB_REPO}/{kind}/develop/{path}{suffix}"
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
            path = unquote(urlsplit(_unescape_md(target)).path)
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
