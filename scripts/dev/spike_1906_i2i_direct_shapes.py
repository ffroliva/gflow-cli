"""Spike #1906: measure image-reference shapes on direct ``ogiZ0b`` (flow.google.com).

Runs ``gflow image i2i`` in-process with the route predicate widened so the shape under
test goes direct, and with three fail-closed guards:

- the UI fallback is replaced by an error, so nothing is ever driven in the composer;
- every request of the direct client passes a guard transport. A GET passes. A POST must be
  ``batchexecute`` naming exactly ``["ogiZ0b"]`` in the URL and in ``f.req`` together, with
  a decodable body whose media ids, model and entry count are the expected ones, and only
  with ``--send`` and only once. Anything else, an undecodable body or a guard error, is
  aborted before a byte is written (``httpx.ConnectError``);
- ``--caption image`` rewrites every chip caption of the built body to ``"image"``, the
  stand-in an uncaptioned reference gets, so a captioned catalogue entry measures the
  uncaptioned shape.

``--capture-ui`` instead drives Flow's own composer (``ui_automation``) and records the
``ogiZ0b`` body the page builds, which the submit guard then aborts in the browser: this is
how the several-reference chip layout was captured.

Without ``--send`` the body is built and recorded but the POST is aborted (dry run). Images
cost no Veo credits (they spend the model's daily image quota).

    uv run python scripts/dev/spike_1906_i2i_direct_shapes.py --profile P --project ID \
        --ref MEDIA [--ref MEDIA] [--model nano2-lite] [--caption image] [--send]

Findings print as one redacted JSON object; the generated image path comes from the CLI.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from typing import Any
from urllib.parse import parse_qs, unquote_plus

import httpx

from gflow_cli.api import generation_route
from gflow_cli.api.image import Model
from gflow_cli.api.transports import frame_builder
from gflow_cli.api.transports._mc_common import batch_rpcids, url_rpcids
from gflow_cli.api.transports.direct_http import _gateway, _images
from gflow_cli.api.transports.direct_http._transport import DirectHttpTransport

FINDINGS: dict[str, Any] = {"posts": [], "aborted": []}
_URL = re.compile(r"https?://[^\s\"'\\]+")
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{40,}")
#: Reads the direct path may send (FLOW_WIRE_RPCS.md); every other rpc id is aborted.
READ_RPCS = frozenset({"ngNC2", "UpteDb", "as29s", "Zzl0ze", "DTaVef", "jwpduf", "HTrJv"})


def decode_ogiz0b(body: str) -> dict[str, Any]:
    """``{rpcids, entries: [{media, model}], captions}`` of an ``ogiZ0b`` body; raises if
    the body is not one."""
    if "f.req=%5B" in body or "f.req=%5b" in body:  # form-encoded (the direct client)
        body = unquote_plus(body)
    # The page's body arrives decoded; read the JSON value right after ``f.req=``.
    outer, _ = json.JSONDecoder().raw_decode(body, body.index("f.req=") + len("f.req="))
    frames = [frame for batch in outer for frame in batch]
    rpcids = [frame[0] for frame in frames]
    inner = json.loads(frames[0][1])
    entries = [{"media": sorted(m[0] for m in (e[2] or [])), "model": e[5]} for e in inner[1]]
    return {"rpcids": rpcids, "entries": entries, "document": inner[1][0][8]}


class Guard(httpx.AsyncBaseTransport):
    def __init__(self, *, send: bool, media: list[str], model: str) -> None:
        self._inner = httpx.AsyncHTTPTransport(trust_env=False)
        self._send, self._media, self._model = send, sorted(media), model
        self._sent = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            verdict = self._verdict(request)
        except Exception as exc:  # noqa: BLE001 - fail closed on any guard error
            verdict = f"guard_error:{type(exc).__name__}"
        if verdict != "send":
            FINDINGS["aborted"].append({"url_path": request.url.path, "why": verdict})
            raise httpx.ConnectError(f"spike guard aborted: {verdict}", request=request)
        response = await self._inner.handle_async_request(request)
        if request.method == "GET":
            return response
        content = await response.aread()
        # A refusal's reply carries Flow's reason; a success carries signed media URLs, which
        # are redacted (with any long token-like run) before the reply is recorded.
        reply = _URL.sub("<url>", content.decode("utf-8", "replace"))
        FINDINGS.setdefault("replies", []).append(_TOKEN.sub("<redacted>", reply)[:800])
        headers = [
            (k, v)
            for k, v in response.headers.items()
            if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        ]
        return httpx.Response(response.status_code, headers=headers, content=content)

    def _verdict(self, request: httpx.Request) -> str:
        if request.method == "GET":
            return "send"
        if not request.url.path.endswith("/batchexecute"):
            return "not_batchexecute"
        body = request.content.decode("utf-8")
        from_url = url_rpcids(str(request.url))
        ids = list(batch_rpcids(from_url, parse_qs(body).get("f.req", [""])[0]))
        if ids and set(from_url) | set(ids) <= READ_RPCS:
            return "send"
        if list(from_url) != ["ogiZ0b"] or ids != ["ogiZ0b"]:
            return f"rpcids:{from_url}/{ids}"
        decoded = decode_ogiz0b(body)
        FINDINGS["posts"].append(
            {
                "entries": decoded["entries"],
                "captions": [c for c in _strings(decoded["document"]) if c in _CAPTIONS],
            }
        )
        if len(decoded["entries"]) != 1:
            return "entry_count"
        entry = decoded["entries"][0]
        if entry["media"] != self._media or entry["model"] != self._model:
            return "unexpected_media_or_model"
        if not self._send:
            return "dry_run"
        if self._sent:
            return "second_submit"
        self._sent = True
        return "send"

    async def aclose(self) -> None:
        await self._inner.aclose()


_CAPTIONS: set[str] = set()


def _strings(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [s for child in node for s in _strings(child)]
    return []


def install(args: argparse.Namespace) -> None:
    model = Model.from_cli(args.model)
    guard = Guard(send=args.send, media=args.ref, model=generation_route.IMAGE_WIRE_MODELS[model])
    real_client = _gateway._client  # pyright: ignore[reportPrivateUsage]
    _images._client = lambda _t: real_client(guard)  # pyright: ignore[reportPrivateUsage]
    generation_route._references_measured = lambda _r: True  # pyright: ignore[reportPrivateUsage]
    generation_route._model_shape_measured = lambda _r: True  # pyright: ignore[reportPrivateUsage]

    async def no_ui(*_a: Any, **_k: Any) -> Any:
        msg = "spike: UI fallback blocked"
        raise RuntimeError(msg)

    DirectHttpTransport.generate_images_ui = no_ui  # type: ignore[method-assign]
    real_build = frame_builder.build_ogiz0b_body

    def build(**kw: Any) -> str:
        if args.caption is not None:
            kw["references"] = tuple((mid, args.caption) for mid, _ in kw["references"])
        _CAPTIONS.update(caption for _, caption in kw["references"])
        return real_build(**kw)

    _images.build_ogiz0b_body = build  # pyright: ignore[reportPrivateUsage]


def install_capture() -> None:
    """``--capture-ui``: drive the composer and record Flow's own ``ogiZ0b`` body, which the
    submit guard then ABORTS in the browser (its problem string is never ``None``)."""
    from gflow_cli.api.transports import _mc_common, _mc_submit_observe

    def capture(body: str, *_a: Any, **_k: Any) -> str:
        try:
            decoded = decode_ogiz0b(body)
            FINDINGS["posts"].append(
                {"entries": decoded["entries"], "document": decoded["document"]}
            )
        except Exception as exc:  # noqa: BLE001 - the abort below must still happen
            FINDINGS["aborted"].append({"why": f"undecodable:{type(exc).__name__}"})
        return "spike #1906: submit captured and aborted"

    _mc_common._image_body_problem = capture  # pyright: ignore[reportPrivateUsage]
    _mc_submit_observe._image_body_problem = capture  # pyright: ignore[reportPrivateUsage]


def main() -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--profile", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--ref", action="append", required=True)
    p.add_argument("--model", default="nano2")
    p.add_argument("--caption", default=None)
    p.add_argument("--prompt", default="the same scene at night, watercolor style")
    p.add_argument("--send", action="store_true")
    p.add_argument("--capture-ui", action="store_true")
    args = p.parse_args()
    if args.capture_ui:
        install_capture()
    else:
        install(args)
    from gflow_cli.cli import main as cli

    transport = "ui_automation" if args.capture_ui else "direct_http"
    argv = ["image", "i2i", args.prompt, "--profile", args.profile, "--project", args.project]
    argv += ["--model", args.model, "--transport", transport, "--json"]
    for ref in args.ref:
        argv += ["--ref", ref]
    try:
        cli.main(args=argv, standalone_mode=False)
        FINDINGS["exit"] = 0
    except SystemExit as exc:
        FINDINGS["exit"] = exc.code
    except Exception as exc:  # noqa: BLE001 - recorded, the spike reports every outcome
        FINDINGS["exit"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    print(json.dumps(FINDINGS, indent=1), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
