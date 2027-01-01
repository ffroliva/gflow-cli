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

Relative links are resolved against the canonical file: a link to a published page becomes
a site-relative path, and a link to any other repository file or directory becomes an absolute
GitHub URL on ``develop``, the default branch. ``--check`` reports, as ``UNRESOLVED-LINK``, any
published page that still holds a relative link resolving to no published file, and as
``MISSING-DESCRIPTION`` / ``DESCRIPTION-LENGTH`` any page without its own meta description.

Usage:
    python scripts/ci/generate_website_docs.py           # write the mirror
    python scripts/ci/generate_website_docs.py --check    # CI: check drift, orphans, links
"""

from __future__ import annotations

import bisect
import html
import json
import os
import posixpath
import re
import sys
from collections.abc import Iterator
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
    "announcements.md",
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
    # GitHub and `gflow docs` show an iframe as raw text, so the canonical page carries a
    # linked thumbnail and only the site gets the player.
    "FIRST_VIDEO_RECIPE.md": (
        (
            "[![Watch the video: the kitten presenter from the gflow 0.120 announcement]"
            "(https://i.ytimg.com/vi/EbPpdjdAI7w/maxresdefault.jpg)](https://youtu.be/EbPpdjdAI7w)",
            '<iframe src="https://www.youtube-nocookie.com/embed/EbPpdjdAI7w" '
            'title="The kitten presenter from the gflow 0.120 announcement" '
            'style="width:100%;aspect-ratio:16/9;border:0" '
            'allow="encrypted-media; picture-in-picture; fullscreen" allowfullscreen '
            'loading="lazy">'
            "</iframe>",
        ),
    ),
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

# Each mirrored page's meta description, written into its front matter (Material reads
# `page.meta.description`). Without one every page falls back to `site_description`, and search
# engines report the duplicates. Site-only pages carry the same field by hand. `--check` fails on
# any published page whose description is missing or outside DESCRIPTION_LENGTH.
DESCRIPTION_LENGTH = range(120, 161)
DESCRIPTIONS: dict[str, str] = {
    "ACCOUNT_SAFETY.md": (
        "How gflow-cli limits account risk when it automates Google Flow: human-like pacing, "
        "loud failures instead of retries, and honest reports when Google blocks."
    ),
    "ARCHITECTURE.md": (
        "How gflow-cli is organised: a modular monolith with CLI and MCP interfaces, transports "
        "for Google Flow, a local catalog, and the rules between modules."
    ),
    "AUTHENTICATION.md": (
        "How gflow-cli signs in to Google Flow: one browser login, a reusable profile, headless "
        "renewal, several accounts, and how to revoke a saved session."
    ),
    "IMAGE_TO_VIDEO.md": (
        "Turn an image into a video with Google Flow from the command line or an AI assistant: "
        "gflow video i2v, start and end frames, models and credits."
    ),
    "QUICKSTART_ZH.md": (
        "gflow-cli 中文快速上手：安装并登录后，用命令行或 AI 助手（MCP）"
        "调用 Google Flow 生成 Veo 视频和 Nano Banana 图片。包含安装步骤、"
        "文生图与图生视频示例、Claude Desktop 和 Cursor 的接入方法，"
        "以及账号与地区要求。"
    ),
    "BROWSER_MODES.md": (
        "When gflow-cli opens a browser: headless to mint reCAPTCHA tokens or drive measured Flow "
        "surfaces, a visible window for the rest, and the mode of each command."
    ),
    "FIRST_VIDEO_RECIPE.md": (
        "Make a first AI video with gflow-cli from nothing: create an avatar and a desk studio "
        "in Google Flow, make the avatar talk, give it a voice and add free music."
    ),
    "AVATAR_VIDEO_RECIPE.md": (
        "A gflow-cli recipe for a talking-avatar video: one Google Flow character speaking across "
        "three camera angles, joined into one cut, with prompts and a script."
    ),
    "CAPABILITIES.md": (
        "What gflow-cli can and cannot drive on Google Flow, declared by gflow capabilities so "
        "agents and pipelines can plan instead of learning by failing."
    ),
    "CHARACTER.md": (
        "Reusable Google Flow Characters with gflow-cli: create a face and voice once, attach it "
        "to Veo video and images, and keep the same actor across scenes."
    ),
    "CONFIGURATION.md": (
        "Every gflow-cli setting: CLI flags, GFLOW_CLI_ environment variables and .env files, "
        "their precedence and defaults, and how gflow config reads and writes them."
    ),
    "DATA_LAYER.md": (
        "The gflow-cli local SQLite catalog: what it records for every image, batch and video, "
        "how to query it, and how to sync it with your Google Flow projects."
    ),
    "DEBUGGING.md": (
        "Where to look when gflow-cli breaks: HTTP-layer logs, automatic incident bundles, gflow "
        "feedback, and the tools for inspecting Google Flow's live interface."
    ),
    "DEVELOPMENT.md": (
        "The gflow-cli development process for contributors: branching model, pull request "
        "protocol, quality and end-to-end gates, and the release pipeline."
    ),
    "E2E_TESTING.md": (
        "How gflow-cli tests against the live Google Flow API: the layered strategy, the cost of "
        "each end-to-end marker, how to run each layer and how to add tests."
    ),
    "ERRORS.md": (
        "The gflow-cli error reference: RFC 9457 Problem Details from the CLI and MCP server, "
        "stable exit codes per error class, and the recovery step for each."
    ),
    "EXTERNAL_STORAGE.md": (
        "Write gflow-cli images and videos straight to Google Cloud Storage, Amazon S3 or an "
        "S3-compatible bucket such as MinIO by setting GFLOW_CLI_STORAGE_URI."
    ),
    "FILM_IMAGE_RECIPE.md": (
        "A recipe for film character and prop sheets with gflow-cli: generate the first image "
        "with image t2i, then carry its look into the next ones with image i2i."
    ),
    "INSTRUCTIONS.md": (
        "Persistent Agent-Mode instruction cards in gflow-cli: the --instruction flag, the gflow "
        "instructions commands, movie.toml blocks and the matching MCP tools."
    ),
    "KNOWN_ISSUES.md": (
        "Known gflow-cli issues: behaviour that is broken, surprising or limited by design when "
        "driving Google Flow, each with its workaround and tracking issue."
    ),
    "GOOGLE_FLOW_MCP.md": (
        "Connect Claude, Codex, Cursor or VS Code to Google Flow: a free, open-source MCP "
        "server for Veo video and Nano Banana images, set up in three commands."
    ),
    "GOOGLE_FLOW_ANTIGRAVITY.md": (
        "Google Flow MCP setup for Antigravity: add gflow-cli with one command to generate Veo "
        "video and Nano Banana images from the Antigravity app, CLI or IDE."
    ),
    "GOOGLE_FLOW_CLAUDE_CODE.md": (
        "Google Flow in Claude Code: add the free gflow-cli MCP server or plugin to "
        "generate Veo video and Nano Banana images with your own Google account."
    ),
    "GOOGLE_FLOW_CODEX.md": (
        "Google Flow in Codex: add the free gflow-cli MCP server with one command to "
        "generate Veo video and Nano Banana images with your own Google account."
    ),
    "GOOGLE_FLOW_BULK_IMAGE_GENERATOR.md": (
        "A free Google Flow bulk image generator for the command line: put one prompt per "
        "line in a text file and download every image, with no browser extension."
    ),
    "QUICKSTART_JA.md": (
        "gflow-cli 日本語クイックスタート：インストールとサインインのあと、コマ"
        "ンドラインや AI アシスタント（MCP）から Google Flow を使い、"
        "Veo の動画と Nano Banana の画像を生成します。インストール手順、"
        "生成の例、Claude Code と Codex の接続方法を掲載しています。"
    ),
    "GOOGLE_FLOW_API.md": (
        "Google Flow has no public API. Compare the official Gemini API with automating Flow on "
        "your own credits, and call Flow from a script or over HTTP."
    ),
    "COMPARISON.md": (
        "gflow-cli, flow-mcp, FlowKit and useapi.net compared: how each Google Flow automation "
        "tool installs, runs and is priced, and which one fits."
    ),
    "MCP.md": (
        "Reference for the gflow-cli MCP server: every tool, stdio and HTTP transports, client "
        "configuration, credit controls and the security model."
    ),
    "MEDIA_LIBRARY.md": (
        "How Google Flow stores, names and lists project media, and the pitfalls gflow-cli found "
        "while driving it, reverse-engineered from live observation."
    ),
    "MOVIE.md": (
        "gflow movie turns one TOML manifest into a sequence of Veo clips that reuse the same "
        "characters in every scene, on a best-effort basis. The manifest reference."
    ),
    "OVERVIEW.md": (
        "A one-page brief for agents using gflow-cli: the CLI and MCP surfaces, JSON envelopes, "
        "exit codes, and what to read when a Google Flow call fails."
    ),
    "PROMPT_EXPANSION.md": (
        "The creative-director tool in gflow-cli rewrites a terse prompt into a vivid one with "
        "Google's five-component formula, through any OpenAI-compatible model."
    ),
    "SECURITY.md": (
        "gflow-cli security: the threat model for a local CLI that holds Google session cookies, "
        "how secrets are stored and redacted, and how to report a vulnerability."
    ),
    "SPONSORS.md": (
        "Sponsor gflow-cli, the open-source MCP server and CLI for Google Flow kept working by "
        "one maintainer, and see who funds its upkeep and live testing."
    ),
    "TELEMETRY.md": (
        "What gflow-cli telemetry collects: local command counters and one weekly report with no "
        "install or account identifier, and how to turn uploads off."
    ),
    "TOOLS.md": (
        "gflow-cli tools: TOML-defined prompt transforms, the CLI analogue of Google Flow's Tools "
        "menu, run with gflow tools or --tool on a generation command."
    ),
    "USAGE.md": (
        "The gflow-cli command reference: every command and option for auth, image, video, "
        "character, movie, data, MCP and serve, with examples and exit codes."
    ),
    "USER_GUIDE.md": (
        "Task-oriented gflow-cli walkthroughs: sign in, then generate Veo video and Nano "
        "Banana images on Google Flow from the terminal, in batches or with characters."
    ),
}


def _front_matter(dest_name: str) -> str:
    """The YAML front matter carrying ``dest_name``'s description, or "" when it has none."""
    if dest_name not in DESCRIPTIONS:
        return ""
    # For printable text a JSON string is a valid double-quoted YAML scalar (a test pins that).
    return f"---\ndescription: {json.dumps(DESCRIPTIONS[dest_name], ensure_ascii=False)}\n---\n\n"


_DESCRIPTION_LINE = re.compile(
    # each line group stops at the closing delimiter, so a later `description:` never matches
    r'\A---\n(?:(?!---\n).*\n)*?description: ("(?:[^"\\\n]|\\.)*")\n(?:(?!---\n).*\n)*?---\n'
)


def _description_problems() -> Iterator[str]:
    """Published pages whose front matter lacks a unique description of DESCRIPTION_LENGTH chars.

    Only the generator's own form is read: one ``description: "<JSON string>"`` line.
    """
    lo, hi = DESCRIPTION_LENGTH.start, DESCRIPTION_LENGTH.stop - 1
    seen: dict[str, str] = {}
    for page in sorted(_WEB.rglob("*.md")):
        rel = page.relative_to(_REPO).as_posix()
        m = _DESCRIPTION_LINE.match(page.read_text(encoding="utf-8"))
        try:
            text = json.loads(m[1]) if m else None
        except json.JSONDecodeError:
            text = None
        if text is None:
            yield f'MISSING-DESCRIPTION: {rel} (want one description: "..." line in front matter)'
        elif (n := len(text)) not in DESCRIPTION_LENGTH:
            yield f"DESCRIPTION-LENGTH: {rel}: {n} chars, want {lo}-{hi}"
        elif text in seen:
            yield f"DUPLICATE-DESCRIPTION: {rel} repeats {seen[text]}"
        else:
            seen[text] = rel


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


_MD_UNESCAPE = re.compile(
    r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])"
    r"|(&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});)"
)


def _unescape_md(value: str) -> str:
    return _MD_UNESCAPE.sub(
        lambda m: m[1] if m[1] is not None else html.unescape(m[2]),
        value,
    )


_FENCE = re.compile(r"^[ \t>]*(`{3,}|~{3,})")
# A fence opens only on a header superfences accepts; a header it rejects is text, and reading
# one differently shifts how the fences after it pair. Its two passes, ported: the header shape
# (RE_NESTED_FENCE_START), a language and then {attrs} or options each ending at a space or the
# end of the line, and then each option read again (RE_OPTIONS) and checked against the three
# the site's highlighter accepts. Text between options that is not one is ignored. Like the
# superfences regex it ports, rejecting a header of many quoted options takes exponential time;
# the renderer takes as long, so the site build stalls on such a page before this check does.
_FENCE_INFO = re.compile(
    r"[ \t]*(?:\.?[\w#.+-]+(?=[ \t]|$))?(?:[ \t]*\{[^\n]*\}|(?P<options>(?:[ \t]*"
    r"[a-zA-Z][a-zA-Z0-9_]*(?:=([\"']).*?\2)?(?=[ \t]|$))+))?[ \t]*"
)
_OPTION = re.compile(r"([a-zA-Z][a-zA-Z0-9_]*)(?:=([\"'])(.*?)\2)?")
# A bare option takes its own name as its value; title takes any value, linenums is checked by
# prefix only.
_OPTION_VALUE = {
    "title": re.compile(""),
    "hl_lines": re.compile(r"\d+(?:-\d+)?(?:[ \t]+\d+(?:-\d+)?)*$"),
    "linenums": re.compile(r"\d"),
}
# A code span on one line, not opened by an escaped backtick: a stray backtick in a table row or
# a heading must not swallow the lines after it. A multi-line span is scanned as prose (loudly).
_CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)(?:[^`\n]|`(?!\1))*?(?<!`)\1(?!`)")
# An inline link's destination, bracketed or bare, tried in that order; then ")" or a title.
_INLINE_DEST = (
    re.compile(r"\]\([ \t]*<([^<>\n]*)>"),
    re.compile(r"\]\([ \t]*((?:[^\s()\\]|\\.|\((?:[^\s()]|\([^\s()]*\))*\))+)"),
)
_INLINE_CLOSE = re.compile(r"[ \t]*\)")
# Any whitespace before the title, but no blank line (spaces and tabs only): it ends the paragraph.
_TITLE_OPEN = re.compile(r"(?:[^\S\r\n]|(?:\r\n?|\n)(?![ \t]*(?:[\r\n]|$)))+([\"'])")
# A title ends at the first closing quote on its line followed by ")", so it may hold quotes and
# ")". Every such end is found once and bisected: a lazy title regex would rescan the rest of
# its line once per "](", which is quadratic on a line of unclosed titles.
_TITLE_END = re.compile(r"([\"'])[ \t]*\)")
# A definition ends at its optional title; text after the destination makes the line prose.
_REF_DEF = re.compile(
    r"^[ \t>]*\[[^\]\n]+\]:[ \t]*(?:<([^<>\n]*)>|(\S+))"
    # Titles are greedy, as Python-Markdown reads them: "a "b" c" and (see (x)) are one title.
    r"(?:[ \t]+(?:\"[^\n]*\"|'[^\n]*'|\([^\n]*\)))?[ \t]*$",
    re.MULTILINE,
)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
# Served with an image type from raw/; SVG is left out because GitHub serves it as plain text.
_RAW_IMAGES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})


def _blank(m: re.Match[str]) -> str:
    return " " * len(m[0])


def _blank_comments(text: str) -> str:
    # str.find, not a lazy regex: an unclosed "<!--" would rescan to the end once per opener.
    # Newlines go too: a comment opened mid-line does not start a new line where it closes.
    out: list[str] = []
    i = 0
    while (start := text.find("<!--", i)) != -1 and (end := text.find("-->", start + 4)) != -1:
        out += [text[i:start], " " * (end + 3 - start)]
        i = end + 3
    return "".join(out) + text[i:]


def _mask(text: str) -> str:
    """Blank fenced code, HTML comments and code spans in place, so offsets still index ``text``.

    shortcut: matches what the docs use, not full Markdown. Indented code, admonition bodies,
    multi-line code spans, a code span opened after an escaped backslash or holding another
    backtick run, unused or malformed reference definitions, raw HTML blocks, an escaped ``\\[``
    and a ``](`` in prose with no link text are scanned as links, so a link-shaped example there
    is rewritten or fails ``--check`` loudly. Missed without a warning: a link whose ``](`` and
    destination sit on two lines, parentheses nested three deep, a destination with an
    unbracketed space, a link between an inline ``<!-->`` (an empty comment to the renderer) and
    a later ``-->``, a link after a ``<!--`` opened mid-line and not closed in its block (the
    renderer shows that opener as text), an ``href`` in raw HTML, an inline title that continues
    onto the next line, and an inline link with a parenthesized or unterminated title, which the
    site renders broken anyway. Upgrade only when a page needs one
    of these. A fence opened inside an HTML comment and closed after it is masked on purpose: the
    site's superfences renders the lines between as a code block.
    """
    # Code spans first, so a backticked `<!--` does not open a comment.
    # Markdown breaks lines at "\n", "\r\n" and a bare "\r"; splitlines() also breaks at form feeds.
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)?", text)
    return _blank_comments(_CODE_SPAN.sub(_blank, _mask_fences(lines)))


def _mask_fences(lines: list[str]) -> str:
    # Follows superfences' own scanner (search_nested): a fence is masked only once it closes. A
    # line that abandons it is consumed, and scanning resumes after it; a fence still open at the
    # end of the file masks nothing. Markdown expands tabs to stops of four before superfences
    # reads a line, so the rules read expanded copies and the masking keeps the original text.
    out = list(lines)
    view = [line.expandtabs(4) for line in lines]
    i = 0
    while i < len(lines):
        m = _FENCE.match(view[i])
        if not m or not _opens_fence(view[i][m.end() :].rstrip("\r\n")):
            i += 1
            continue
        found = _fence_end(view, i, m)
        if found is None:
            break
        end, closed = found
        if closed:
            out[i : end + 1] = (re.sub(r"[^\r\n]", " ", line) for line in lines[i : end + 1])
        i = end + 1
    return "".join(out)


def _opens_fence(header: str) -> bool:
    shape = _FENCE_INFO.fullmatch(header)
    if not shape:
        return False
    # A repeated option keeps its last value, as superfences collects them into a dict.
    values = {o[1]: o[3] if o[2] else o[1] for o in _OPTION.finditer(shape["options"] or "")}
    return all(k in _OPTION_VALUE and _OPTION_VALUE[k].match(v) for k, v in values.items())


def _fence_end(lines: list[str], start: int, opener: re.Match[str]) -> tuple[int, bool] | None:
    # The line that closes the fence (True) or abandons it (False); None if it runs to the end.
    prefix = lines[start][: opener.start(1)]
    width, depth = len(prefix), prefix.count(">")
    closer = re.compile(re.escape(opener[1]) + r"[ \t]*$")
    blank = False
    for j in range(start + 1, len(lines)):
        line = lines[j].rstrip("\r\n")
        k = 0
        while k < min(width, len(line)) and line[k] in " \t>":
            k += 1
        ws, content = line[:k], line[k:]
        level = ws.count(">")
        if level > depth:
            return j, False
        # Python-Markdown empties a line of only spaces before superfences reads it.
        if not line.strip(" \t") or not (content if depth else content.strip()):
            blank = True
            continue
        # ws is capped at the opener's width, so this is a shorter prefix; in a quote a shallower
        # one of the same width continues the fence until a blank line.
        if len(ws) < width:
            return j, False
        if blank and level < depth:
            return j, False
        if closer.match(content):
            return j, True
        blank = False
    return None


def _inline_links(text: str) -> Iterator[tuple[int, int, int]]:
    """Yield the start, and the destination's span, of each inline link, left to right."""
    ends: dict[str, list[tuple[int, int]]] = {'"': [], "'": []}
    for m in _TITLE_END.finditer(text):
        ends[m[1]].append(m.span())
    newlines = [m.start() for m in re.finditer("\n", text)]
    pos = 0
    while (o := text.find("](", pos)) != -1:
        pos = o + 1
        for dest in _INLINE_DEST:
            if (m := dest.match(text, o)) and (end := _link_end(text, m.end(), ends, newlines)):
                yield o, *m.span(1)
                pos = end
                break


def _link_end(
    text: str, i: int, ends: dict[str, list[tuple[int, int]]], newlines: list[int]
) -> int:
    """Where the link whose destination ends at ``i`` ends, or 0 when it is not a link."""
    if close := _INLINE_CLOSE.match(text, i):
        return close.end()
    if not (title := _TITLE_OPEN.match(text, i)):
        return 0
    quotes = ends[title[1]]
    k = bisect.bisect_left(quotes, (title.end(), 0))
    line = bisect.bisect_left(newlines, title.end())
    if k == len(quotes) or (line < len(newlines) and quotes[k][0] > newlines[line]):
        return 0
    return quotes[k][1]


def _relative_links(text: str) -> Iterator[tuple[int, int, str]]:
    masked = _mask(text)
    defs = list(_REF_DEF.finditer(masked))
    def_lines = {m.start() for m in defs}  # A definition's title is not a link of its own.
    spans = [
        (s, e) for o, s, e in _inline_links(masked) if masked.rfind("\n", 0, o) + 1 not in def_lines
    ]
    spans += [m.span(1 if m[1] is not None else 2) for m in defs]
    hits = []
    for s, e in spans:
        t = text[s:e]
        decoded = _unescape_md(t)  # `&#58;` and `&#47;` hide a scheme or a leading '/'.
        if not t or decoded.startswith("/") or _SCHEME.match(decoded):
            continue
        try:
            urlsplit(decoded)
        except ValueError:  # Not a usable URL: leave it as written.
            continue
        hits.append((s, e, t))
    yield from sorted(hits)


def _site_files() -> set[str]:
    # URLs are case-sensitive even on Windows (docs/INDEX.md and the bespoke index.md).
    return {p.relative_to(_WEB).as_posix() for p in _WEB.rglob("*") if p.is_file()}


def _existing(path: Path) -> Path | None:
    """The resolved path if it exists exactly as spelled. Windows also matches another case, an 8.3
    short name or a trailing dot, which the published site and Linux CI do not, so those name no
    file. ``_REPO`` is resolved and the repository tracks no symlinks, so a real file compares
    equal."""
    resolved = path.resolve()
    if not resolved.exists() or str(resolved) != os.path.normpath(path):
        return None
    return resolved


def _site_link(target: str, source_dir: Path, dest_dir: Path, published: dict[Path, Path]) -> str:
    decoded = _unescape_md(target)  # Before splitting: `&#47;` holds a '#' that is not a fragment.
    url = urlsplit(decoded)
    site_path = url.path
    if site_path:
        decoded_path = unquote(site_path)
        canonical = _existing(source_dir / decoded_path)
        destination = published.get(canonical) if canonical else None
        if destination is not None:
            site_path = quote(posixpath.relpath(destination.as_posix(), dest_dir.as_posix()))
        elif canonical is not None:
            if not canonical.is_relative_to(_REPO):
                return target
            kind = "tree" if canonical.is_dir() else "blob"
            if canonical.suffix.lower() in _RAW_IMAGES:
                kind = "raw"  # A blob URL is a GitHub page, which an image link cannot display.
            path = quote(canonical.relative_to(_REPO).as_posix())
            suffix = decoded.removeprefix(url.path)  # Keep GitHub's query and fragment verbatim.
            # develop: the default branch, which the site deploys from and this script checks.
            return f"{_GITHUB_REPO}/{kind}/develop/{path}{suffix}"
        elif _existing(dest_dir / decoded_path) not in published:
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
        rendered = _front_matter(name) + render(name, source.read_text(encoding="utf-8"))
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
        unresolved = list(_unresolved_relative_links()) + list(_description_problems())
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
        print(
            f"website/docs mirror in sync ({len(_mirrored_targets())} files), nav complete, "
            "relative links resolved, descriptions present."
        )
        return 0
    print(f"Regenerated {written} website/docs file(s) from canonical.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
