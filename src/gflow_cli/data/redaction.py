from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Literal, cast

PromptMode = Literal["store", "redacted"]
# "fife_url": the recorder persists the snake_case spelling (recorder.py),
# which the camelCase-only "fifeurl" entry missed (#542).
SENSITIVE_URL_KEYS = {"fifeurl", "fife_url", "signedurl", "downloadurl", "mediaurl"}
SENSITIVE_QUERY_KEYS = ("signature=", "x-goog-signature=", "x-goog-credential=", "expires=")
_REDACTED_URL = "<redacted:url>"
_REDACTED_TOKEN = "<redacted:token>"  # noqa: S105  # the placeholder, not a credential
# An image path that grants access by itself: "/asb/<token>", and "/rd-asb/<token>" that it
# redirects to. Stops at a JSON or markup delimiter, so the rest of a compact reply survives.
# shortcut: a folder literally named "asb" is redacted too; require a token length once real
# token lengths are measured.
ASB_PATH = r"/(?:rd-)?asb/"
ASB_ID = r"""[^\s"'\\,\]<>]+"""
_COOKIE_NAME = re.compile(
    r"__Secure-[\w.-]+|[HSOL]?SID|NID|S?APISID|SIDCC|AEC|COMPASS", re.IGNORECASE
)

# Free-text secret patterns for error_detail scrubbing (#341). `redact_metadata`
# redacts by dict key name / URL markers only, so a secret interpolated into an
# exception message ("HTTP 403: ... Bearer ya29.xxx") would pass through it
# verbatim — these patterns cover the prose case. All case-insensitive: header
# dumps are frequently lowercased ("cookie: sapisid=...").
_SECRET_TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Credentials inside a URL ("http://user:pass@127.0.0.1:7897", #1036's proxy).
    # First, so the email rule below cannot half-redact "pass@host" and leave "user:".
    # The password runs to the LAST "@" before the host: an unencoded "@" in it is common.
    # The scheme is bounded: unbounded, every word start inside a long `a-a-a-` run
    # scanned to its end for "://" (quadratic, 8 s on 40 KB; review of #987 slice 1).
    (
        re.compile(r"\b([a-z][a-z0-9+.-]{0,31}://)[^\s/@:]+:[^\s/]*@", re.IGNORECASE),
        r"\1<redacted:secret>@",
    ),
    # flow.google.com batchexecute material, shapes measured 2026-10-16
    # (docs/superpowers/spikes/2026-10-16-migrated-character-lifecycle-wire.md).
    # An asb link: there is no `Signature=` for the signed-query pattern below to key on.
    # Any host, or none: a selector quotes the bare path (GHSA-pwg7-8jv5-fv5w).
    (
        re.compile(
            rf"""(?:https?://[^\s"'<>\\/]+)?{ASB_PATH}{ASB_ID}""",
            re.IGNORECASE,
        ),
        _REDACTED_URL,
    ),
    # The `at` XSRF value: 28 token chars measured, ':' (or '%3A' in a form body), ms
    # timestamp. The lookbehind lets a match START only where a token run starts, and
    # the length is bounded: unanchored and unbounded, every position inside a long run
    # re-scanned the run for its ':' — quadratic, minutes on a 160 KB body (#852 class).
    (
        re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{20,64}(?::|%3[Aa])\d{13}(?!\d)"),
        _REDACTED_TOKEN,
    ),
    (re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), "<redacted:secret>"),
    (re.compile(r"SAPISIDHASH\s+\S+", re.IGNORECASE), "<redacted:secret>"),
    # Google auth cookie pairs — both header ("SAPISID=x") and equals forms.
    # SAPISIDHASH before SAPISID before the bare SID family so the longest
    # name wins; the lookbehind keeps bare SID from firing inside unrelated words
    # or on the batchexecute `f.sid=` field, which has its own rule below.
    (
        re.compile(
            r"(?<![\w.])(?:__Secure-(?:next-auth\.session-token(?:\.\d+)?|[13]PSID[A-Z]*|[13]PAPISID)"
            r"|SAPISIDHASH|SAPISID|APISID|SSID|HSID|OSID|LSID|SIDCC|SID|NID|AEC|COMPASS)"
            r"\s*=\s*\S+",
            re.IGNORECASE,
        ),
        "<redacted:secret>",
    ),
    # batchexecute form/query fields (#1229): the page's `at` token and session id. No
    # spaces around "=" and stops at "&", so prose and the next field survive.
    (re.compile(r"(?<![\w.])(at|f\.sid)=[^&\s]+"), r"\1=<redacted:secret>"),
    # Account addresses (chooser/login identity in error details and logs).
    # Kept distinct from <redacted:secret>: an address is correlatable PII,
    # not a credential, and operators triage chooser failures by cohort.
    (
        # Bounded so a path is not mistaken for an address: `C:/x@y.co/path` and
        # `/var/x@y.io/cache` are ordinary paths, and this pattern runs on EVERY
        # persisted error detail, transport snippet and worker payload — the one
        # artifact left for debugging a failure, where a silent rewrite cannot be
        # told apart from the original text. The lookbehind rejects a match starting
        # mid-token or right after a path separator; the lookahead rejects one that
        # continues into a path segment.
        # The domain and the path lookahead are bounded (RFC 5321 lengths): unbounded, a
        # long `a.a.a.` run after an "@" took 36 s on 80 KB (review of #987 slice 1). The
        # local part needs no bound: the lookbehind lets it start only after a delimiter.
        re.compile(
            r"(?<![\w.%+/\\-])"
            r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,63}"
            r"(?![\w.-]{0,253}[/\\])",
            re.IGNORECASE,
        ),
        "<redacted:email>",
    ),
    # reCAPTCHA Enterprise tokens (`maseQ` carries one). A shape, not a length: a
    # generic "120+ token chars" rule would also erase Flow media ids, which recovery
    # messages must name. After the rules above, so it cannot cut a Bearer token or an address
    # in two.
    # Matches both 0cAF (modern) and 03AF (v3/legacy) enterprise token prefixes.
    (re.compile(r"(?:0cAF|03AF)[A-Za-z0-9_-]{100,}"), _REDACTED_TOKEN),
    # A cookie jar entry, as JSON or as a Python repr: the name and the value are apart.
    (
        re.compile(
            rf"""(["']name["']\s*:\s*["'](?:{_COOKIE_NAME.pattern})["']"""
            r"""\s*,\s*["']value["']\s*:\s*["'])[^"']*""",
            re.IGNORECASE,
        ),
        r"\1<redacted:secret>",
    ),
    # Basic credentials can be short and entirely alphabetic. Require the header name so
    # ordinary prose such as "Basic knowledge" survives.
    (
        re.compile(
            r"""(\bauthorization\\?["']?\s*[:=]\s*\\?["']?Basic\s+)[a-z0-9+/=]+""",
            re.IGNORECASE,
        ),
        r"\1<redacted:secret>",
    ),
    # A credential named in a header, a setting, a query or a JSON body. The value has to hold a
    # digit and 8 characters, so that "token: missing" and "API_KEY: it is" survive.
    (
        re.compile(
            r"(?<![A-Za-z0-9])(authorization|token|api[-_]?key|secret|password|credential)"
            r"""(\\?["']?\s*[:=]\s*\\?["']?)(?:(?:Basic|Digest|Token)\s+)?"""
            r"""(?=[^\s"'&,;<>\\]{0,512}\d)[^\s"'&,;<>\\]{8,}""",
            re.IGNORECASE,
        ),
        r"\1\2<redacted:secret>",
    ),
    # Credentials recognisable by shape alone: Google OAuth access and refresh tokens, an
    # OpenAI-style or ElevenLabs key, an AWS access key id, a JWT or JWE. Each may start only
    # where a token run starts, so a long run is scanned once.
    (
        re.compile(
            r"(?<![A-Za-z0-9_-])(?:ya29\.[A-Za-z0-9._-]{10,}|1//0[A-Za-z0-9_-]{20,}"
            r"|sk[-_](?=[A-Za-z_-]{0,64}\d)[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Z0-9])"
            r"|eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*){2,4})"
        ),
        "<redacted:secret>",
    ),
    # A Google API key (the Gemini key): "AIza" and 35 key characters. No word boundary:
    # a URL-encoded query ("key%3DAIza…") puts a letter right before it.
    # Last: a Bearer or reCAPTCHA token can contain these 39 characters.
    (re.compile(r"AIza[A-Za-z0-9_-]{35}"), "<redacted:secret>"),
)
# Any whitespace-delimited token carrying signed-query material — covers full
# URLs and bare "path?X-Goog-Signature=..." fragments alike.
#
# Token by token, not one pattern: an unanchored `\S*marker\S*` re-scanned the rest of a
# long whitespace-free run from every position — quadratic (10k URL-like chars took ~2 s;
# council D3, 2026-10-16, the #852 class).
_LINK = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_WHITESPACE_TOKEN = re.compile(r"\S+")
ERROR_DETAIL_MAX_CHARS = 500


def _drop_signed_query_token(match: re.Match[str]) -> str:
    token = match.group()
    # "=" is also written \u003d in raw JSON text and %3D inside another address.
    lowered = token.lower().replace("\\u003d", "=").replace("%3d", "=")
    return _REDACTED_URL if any(marker in lowered for marker in SENSITIVE_QUERY_KEYS) else token


def _drop_sign_in_query(match: re.Match[str]) -> str:
    """The query of a Google sign-in address carries the sign-in state."""
    link, _, query = match.group().partition("?")
    if query and re.match(r"https?://accounts\.google\.com/", link, re.IGNORECASE):
        return f"{link}?<redacted:secret>"
    return match.group()


# Field names whose value is a credential, compared without case, "-" and "_".
_CREDENTIAL_KEYS = frozenset(
    {
        "authorization",
        "proxyauthorization",
        "cookie",
        "setcookie",
        "token",
        "secret",
        "recaptchatoken",
        "accesstoken",
        "refreshtoken",
        "idtoken",
        "daemontoken",
        "apikey",
        "xapikey",
        "xgoogapikey",
        "xiapikey",
        "clientsecret",
        "password",
    }
)


def _is_credential_field(key: object, fields: dict[Any, Any]) -> bool:
    name = str(key).lower().replace("-", "").replace("_", "")
    if name == "value":
        cookie = fields.get("name")
        return isinstance(cookie, str) and _COOKIE_NAME.fullmatch(cookie) is not None
    # ``cookies`` is also a count.
    return name in _CREDENTIAL_KEYS or (name == "cookies" and not isinstance(fields[key], int))


@dataclass(frozen=True)
class PromptFields:
    prompt: str | None
    prompt_hash: str | None
    prompt_redacted: bool


def prompt_fields(prompt: str | None, *, mode: PromptMode) -> PromptFields:
    if prompt is None:
        return PromptFields(prompt=None, prompt_hash=None, prompt_redacted=False)
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    if mode == "redacted":
        return PromptFields(prompt=None, prompt_hash=digest, prompt_redacted=True)
    return PromptFields(prompt=prompt, prompt_hash=digest, prompt_redacted=False)


def redact_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        d = cast("dict[str, Any]", value)
        for key, item in d.items():
            lowered: str = key.lower()
            # `sessionid` joined this set with the extend route (2026-09-01):
            # its clientContext carries one, and while it is not a credential it
            # is account-correlatable and would otherwise survive verbatim into
            # any logged body or diagnostics bundle.
            if lowered in {"token", "recaptchatoken", "sessionid", "session_id"}:
                out[key] = _REDACTED_TOKEN
            elif _is_credential_field(key, d):
                out[key] = "<redacted:secret>"
            elif lowered in SENSITIVE_URL_KEYS and isinstance(item, str):
                out[key] = _REDACTED_URL
            else:
                out[key] = redact_metadata(item)
        return out
    if isinstance(value, list):
        items = cast("list[Any]", value)
        return [redact_metadata(item) for item in items]
    if isinstance(value, str) and any(marker in value.lower() for marker in SENSITIVE_QUERY_KEYS):
        return _REDACTED_URL
    return value


def redact_error_detail(detail: str, *, mode: PromptMode = "store") -> str:
    """Protect a free-text error detail before it is persisted to the DB (#341, #1680).

    Redacted history hashes the entire detail because arbitrary prose can include
    prompt-derived names and catalog listings. In store mode and for diagnostics,
    this scrubs bearer/SAPISIDHASH/cookie-pair secrets, URL credentials,
    flow.google.com's ``at`` XSRF value and ``0cAF…`` / ``03AF…`` reCAPTCHA tokens, and account
    addresses; drops URLs carrying signed-query material and ``/asb/`` and ``/rd-asb/``
    capability links; and truncates post-redaction as defense-in-depth against a scrub bypass.
    """
    if mode == "redacted":
        return "sha256:" + hashlib.sha256(detail.encode("utf-8", errors="replace")).hexdigest()
    return scrub_secrets(detail)[:ERROR_DETAIL_MAX_CHARS]


def scrub_secrets(text: str) -> str:
    """:func:`redact_error_detail` without the length cap, for a caller that runs its own
    rules after this one and trims the result itself (``batchexecute.discovery_head``).
    Trimming first can cut a token into fragments shorter than any pattern's floor."""
    # Before the patterns: a placeholder in the query would end the link early.
    text = _LINK.sub(_drop_sign_in_query, text)
    for pattern, replacement in _SECRET_TEXT_PATTERNS:
        text = pattern.sub(replacement, text)
    # Links first: a whole word also holds the markup or the JSON around a link.
    text = _LINK.sub(_drop_signed_query_token, text)
    return _WHITESPACE_TOKEN.sub(_drop_signed_query_token, text)


def scrub_value(value: Any) -> Any:
    """:func:`scrub_secrets` over a log field of any shape; other values come back as they are.

    An object a renderer would print with ``repr`` is replaced only when its ``repr`` holds a
    secret.
    """
    if isinstance(value, str):
        return scrub_secrets(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, dict):
        fields = cast("dict[Any, Any]", value)
        return {
            key: "<redacted:secret>" if _is_credential_field(key, fields) else scrub_value(item)
            for key, item in fields.items()
        }
    if isinstance(value, (list, tuple)):
        return [scrub_value(item) for item in cast("list[Any]", value)]
    text = repr(value)
    scrubbed = scrub_secrets(text)
    return value if scrubbed == text else scrubbed
