"""The video-to-video edit transport: preparation, credit safety and the submit."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.transports import _mc_multi_submit as multi_mod
from gflow_cli.api.transports import _mc_submit_observe as obs_mod
from gflow_cli.api.transports import migrated_video_edit as edit_mod
from gflow_cli.api.transports._mc_upload_video import UploadedVideo
from gflow_cli.api.transports.batchexecute import (
    STATUS_RUNNING,
    STATUS_SUBMITTED,
    GenerationRecord,
)
from gflow_cli.api.transports.migrated_extend import SourceClip
from gflow_cli.api.video import (
    Aspect,
    EditVideoRequest,
    VideoModel,
    VideoStarted,
)
from gflow_cli.errors import (
    ConfigurationError,
    ContentPolicyError,
    CreditCapExceededError,
    FlowApiError,
    FlowHostMigratedError,
    ReferenceNotFoundError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
)

_PID = "11111111-1111-1111-1111-111111111111"
_MID = "22222222-2222-2222-2222-222222222222"
_WF = "33333333-3333-3333-3333-333333333333"
_REF1 = "44444444-4444-4444-4444-444444444444"
ORIGINAL_STABLE_QUOTE = edit_mod._stable_quote
ORIGINAL_REQUIRE_PROMPT = edit_mod._require_prompt

_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _freq(rpcid: str, inner: Any) -> str:
    return f"f.req={json.dumps([[[rpcid, json.dumps(inner), None, 'generic']]])}"


def _edit_body(model_key: str = "macaron_cookie_edit", refs: tuple[str, ...] = (_REF1,)) -> str:
    refs_wire = [[None, ref] for ref in refs]
    return _freq("jIps6", [[[[None, _WF], None, model_key, 2, None, None, None, None, refs_wire]]])


class _Loc:
    def __init__(self, count: int = 1) -> None:
        self._count = count

    @property
    def first(self) -> _Loc:
        return self

    def locator(self, _sel: str) -> _Loc:
        return self

    def filter(self, **_kw: Any) -> _Loc:
        return self

    async def count(self) -> int:
        return self._count

    async def hover(self, **_kw: Any) -> None:
        return None

    async def wait_for(self, **_kw: Any) -> None:
        return None

    async def click(self, **_kw: Any) -> None:
        return None


class _Page:
    """Just enough page for the two preparation paths; records the route handlers."""

    url = f"https://flow.google.com/project/{_PID}/edit/{_MID}"

    def __init__(self) -> None:
        self.keyboard = MagicMock(insert_text=AsyncMock(), press=AsyncMock(), type=AsyncMock())
        self.routes: list[Any] = []

    def on(self, *_a: Any) -> None:
        return None

    def remove_listener(self, *_a: Any) -> None:
        return None

    async def route(self, _matcher: Any, handler: Any) -> None:
        self.routes.append(handler)

    async def unroute(self, _matcher: Any, handler: Any) -> None:
        self.routes.remove(handler)

    def locator(self, sel: str) -> _Loc:
        return _Loc(0 if sel == edit_mod.CHIP_CONTAINER_SELECTOR else 1)

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def evaluate(self, *_a: Any) -> None:
        return None


def _done_record() -> GenerationRecord:
    return GenerationRecord(
        workflow_id="66666666-6666-6666-6666-666666666666",
        project_id=_PID,
        media_id="77777777-7777-7777-7777-777777777777",
        status=3,
        video_url="https://flow-content.google/v.mp4",
        poster_url=None,
        size_bytes=len(_MP4_BYTES),
    )


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    bad = tmp_path / "secret.png"
    bad.write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----")
    return {"clip": clip, "ref": ref, "bad": bad, "out": tmp_path / "edited.mp4"}


@pytest.fixture
def composer(monkeypatch: pytest.MonkeyPatch, files: dict[str, Path]) -> MagicMock:
    """A composer whose submit checks the edit request the way the browser route does."""
    fake = MagicMock()
    fake.ensure_editor_for = AsyncMock(return_value="classic")
    fake.upload = AsyncMock(return_value=(_REF1, "ref-aaaaaaaa.png"))
    fake.clear_composer = AsyncMock()
    fake.send_prompt = AsyncMock()
    fake._mention_by_name = AsyncMock()

    async def submit(_page: Any, **kwargs: Any) -> GenerationRecord:
        # The edit request the page sends carries exactly the references this run attached.
        body = _edit_body(refs=tuple(kwargs["adopt_ids"]))
        assert kwargs["request_check"]("jIps6", body) is None
        kwargs["on_started"](VideoStarted(media_id=_MID, project_id=_PID, workflow_id="w"))
        return _done_record()

    fake.submit_and_observe = AsyncMock(side_effect=submit)
    fake.download = AsyncMock(return_value=files["out"])
    monkeypatch.setattr(edit_mod, "MigratedComposer", lambda **_: fake)
    monkeypatch.setattr(
        edit_mod,
        "upload_video_for_mention",
        AsyncMock(return_value=UploadedVideo(_MID, _WF, "in-12345678")),
    )
    monkeypatch.setattr(edit_mod, "_apply_main_edit_settings", AsyncMock(return_value=9))
    monkeypatch.setattr(edit_mod, "_attach_by_click", AsyncMock())
    monkeypatch.setattr(edit_mod, "_source_clip", AsyncMock(return_value=SourceClip(_WF, "video")))
    monkeypatch.setattr(edit_mod, "_confirm_editor", MagicMock())
    monkeypatch.setattr(edit_mod, "_anchor", AsyncMock())
    monkeypatch.setattr(edit_mod, "_select_clip_editor_model", AsyncMock())
    monkeypatch.setattr(edit_mod, "_stable_quote", AsyncMock(return_value=9))
    monkeypatch.setattr(edit_mod, "_require_prompt", AsyncMock())
    return fake


async def _run(request: EditVideoRequest, page: _Page | None = None, **kw: Any) -> Any:
    return await edit_mod.run_video_edit(
        page or _Page(),
        request,
        project_id=_PID,
        save=AsyncMock(),
        poll_timeout_s=30.0,
        download=True,
        on_started=kw.pop("on_started", None),
        **kw,
    )


@pytest.mark.asyncio
async def test_unsupported_reference_is_exit_11_before_any_upload(
    files: dict[str, Path], composer: MagicMock
) -> None:
    with pytest.raises(ConfigurationError, match="cannot upload this file") as info:
        await _run(
            EditVideoRequest(
                prompt="g", source_video=files["clip"], reference_images=(files["bad"],)
            )
        )
    assert info.value.charged == "no"
    edit_mod.upload_video_for_mention.assert_not_called()  # type: ignore[attr-defined]
    composer.ensure_editor_for.assert_not_called()


@pytest.mark.asyncio
async def test_360p_on_an_existing_clip_is_refused_before_any_click(
    composer: MagicMock,
) -> None:
    with pytest.raises(FlowHostMigratedError, match="360p"):
        await _run(EditVideoRequest(prompt="g", source_media_id=_MID, resolution="360p"))
    edit_mod._source_clip.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_local_edit_completes_and_reports_checkpoints_around_the_click(
    files: dict[str, Path], composer: MagicMock
) -> None:
    phases: list[str] = []
    started: list[str] = []
    res = await _run(
        EditVideoRequest(
            prompt="golden glow",
            source_video=files["clip"],
            reference_images=(files["ref"],),
            aspect=Aspect.LANDSCAPE,
            resolution="720p",
            max_credits=12,
        ),
        on_started=lambda s: started.append(s.media_id),
        on_checkpoint=lambda cp: phases.append(cp.phase),
    )
    assert res.status.succeeded is True
    assert res.local_path == files["out"]
    assert res.quoted_credits == 9
    assert started == [_MID]
    assert phases == ["submit_attempted", "remote_started"]
    # Clip and reference are committed by click, never by the shared Enter-based mention.
    composer._mention_by_name.assert_not_called()
    assert edit_mod._attach_by_click.await_count == 2  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_clip_editor_edit_completes(files: dict[str, Path], composer: MagicMock) -> None:
    res = await _run(
        EditVideoRequest(
            prompt="add snow",
            source_media_id=_MID,
            max_credits=12,
        )
    )
    assert res.status.succeeded is True
    assert res.quoted_credits == 9
    assert composer.submit_and_observe.await_args.kwargs["submit_selector"] == (
        edit_mod.CLIP_EDITOR_SUBMIT
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["local", "clip"])
async def test_quote_over_the_cap_refuses_before_the_click(
    source: str, files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_apply_main_edit_settings", AsyncMock(return_value=20))
    monkeypatch.setattr(edit_mod, "_stable_quote", AsyncMock(return_value=20))
    src: dict[str, Any] = (
        {"source_video": files["clip"]} if source == "local" else {"source_media_id": _MID}
    )
    phases: list[str] = []
    with pytest.raises(CreditCapExceededError) as info:
        await _run(
            EditVideoRequest(prompt="g", max_credits=0, **src),
            on_checkpoint=lambda cp: phases.append(cp.phase),
        )
    assert info.value.charged == "no"
    composer.submit_and_observe.assert_not_called()
    assert phases == []


@pytest.mark.asyncio
async def test_an_unreadable_quote_with_a_cap_refuses(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_stable_quote", AsyncMock(return_value=None))
    with pytest.raises(CreditCapExceededError):
        await _run(EditVideoRequest(prompt="g", source_media_id=_MID, max_credits=50))
    composer.submit_and_observe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("rpcid", ["jIps6", "YhhmEf"])
async def test_a_submit_the_page_sends_while_preparing_is_aborted(
    rpcid: str, files: dict[str, Path], composer: MagicMock
) -> None:
    """A stray Enter during preparation would bill before the cap is checked."""
    page = _Page()
    aborted: list[str] = []

    async def stray_enter(*_a: Any, **_kw: Any) -> None:
        route = MagicMock(abort=AsyncMock(side_effect=lambda: aborted.append(rpcid)))
        request = MagicMock(
            url=f"https://flow.google.com/_/batchexecute?rpcids={rpcid}",
            post_data=_edit_body() if rpcid == "jIps6" else _freq(rpcid, []),
        )
        await page.routes[0](route, request)

    composer.send_prompt = AsyncMock(side_effect=stray_enter)
    with pytest.raises(WireFormatError, match="still preparing the video edit") as info:
        await _run(
            EditVideoRequest(
                prompt="g", source_video=files["clip"], reference_images=(files["ref"],)
            ),
            page=page,
        )
    assert aborted == [rpcid]
    assert info.value.charged == "no"
    composer.submit_and_observe.assert_not_called()
    assert page.routes == []


@pytest.mark.asyncio
async def test_a_playwright_timeout_while_preparing_is_a_typed_refusal(
    files: dict[str, Path], composer: MagicMock
) -> None:
    composer.send_prompt = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 5000ms"))
    with pytest.raises(UiSelectorDriftError, match="did not respond") as info:
        await _run(EditVideoRequest(prompt="g", source_video=files["clip"]))
    assert info.value.charged == "no"


@pytest.mark.asyncio
async def test_agent_only_composer_is_refused_before_the_upload(
    files: dict[str, Path], composer: MagicMock
) -> None:
    composer.ensure_editor_for = AsyncMock(return_value="agent_only")
    with pytest.raises(FlowHostMigratedError, match="agent-only"):
        await _run(EditVideoRequest(prompt="g", source_video=files["clip"]))
    edit_mod.upload_video_for_mention.assert_not_called()  # type: ignore[attr-defined]


# --- the settled quote and the clip editor's model check ---------------------------


class _Clock:
    """A fake event-loop clock that ``asyncio.sleep`` advances."""

    def __init__(self) -> None:
        self.now = 0.0

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(edit_mod.asyncio, "get_running_loop", lambda: fake)
    monkeypatch.setattr(edit_mod.asyncio, "sleep", fake.sleep)
    return fake


def _reads(*values: int | None) -> Any:
    seq = iter(values)
    last: list[int | None] = [None]

    async def read() -> int | None:
        last[0] = next(seq, last[0])
        return last[0]

    return read


@pytest.mark.asyncio
async def test_a_quote_is_taken_only_once_it_has_held_for_the_settle_time(clock: _Clock) -> None:
    """Two equal reads 0.25 s apart are not settled: a re-price may start late."""
    quoted = await edit_mod._stable_quote(_reads(10, 10, 10, 15))
    assert quoted == 15
    assert clock.now >= edit_mod.QUOTE_SETTLE_S


@pytest.mark.asyncio
async def test_a_quote_that_keeps_changing_or_is_unreadable_is_none(clock: _Clock) -> None:
    flapping = iter(range(1000))

    async def read() -> int | None:
        return next(flapping)

    assert await edit_mod._stable_quote(read) is None
    assert await edit_mod._stable_quote(_reads(None)) is None


@pytest.mark.asyncio
async def test_no_quote_is_read_without_a_cap(files: dict[str, Path], composer: MagicMock) -> None:
    res = await _run(EditVideoRequest(prompt="g", source_media_id=_MID))
    assert res.quoted_credits is None
    edit_mod._stable_quote.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_the_clip_editor_quote_is_read_from_the_prompt_box_with_menus_closed(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[str] = []

    async def label(_page: Any, selector: str) -> int | None:
        read.append(selector)
        return 7

    monkeypatch.setattr(edit_mod, "_read_label", label)
    monkeypatch.setattr(edit_mod, "_stable_quote", ORIGINAL_STABLE_QUOTE)
    monkeypatch.setattr(edit_mod, "QUOTE_SETTLE_S", 0.0)
    res = await _run(EditVideoRequest(prompt="g", source_media_id=_MID, max_credits=9))
    assert res.quoted_credits == 7
    assert set(read) == {edit_mod.CLIP_EDITOR_CREDIT_LABEL}


# --- the jIps6 request check ----------------------------------------------------------


def _entry_body(refs_wire: Any, aspect: Any = 2) -> str:
    return _freq(
        "jIps6",
        [[[[None, _WF], None, "macaron_cookie_edit", aspect, None, None, None, None, refs_wire]]],
    )


@pytest.mark.parametrize(
    ("refs_wire", "expected"),
    [
        ([[None, _REF1], ["bad"]], (_REF1,)),  # an unreadable slot is not skipped
        ([[None, _REF1], [None, _MID]], (_MID, _REF1)),  # order matters
        ([[None, _REF1], [None, _REF1]], (_REF1,)),  # a duplicate is not one reference
    ],
    ids=["unreadable", "order", "duplicate"],
)
def test_the_reference_check_fails_closed(refs_wire: Any, expected: tuple[str, ...]) -> None:
    err = edit_mod.edit_request_problem(
        "jIps6", _entry_body(refs_wire), workflow_id=_WF, expected_reference_ids=expected
    )
    assert isinstance(err, WireFormatError), err


def test_an_unreadable_aspect_is_refused_when_one_was_asked() -> None:
    err = edit_mod.edit_request_problem(
        "jIps6", _entry_body([], aspect=None), workflow_id=_WF, expected_aspect=Aspect.PORTRAIT
    )
    assert isinstance(err, WireFormatError)
    assert "could not read the aspect" in err.detail


@pytest.mark.parametrize("rpcid", ["ogiZ0b", "fZytfe", "YhhmEf", "eb1hJf", "MZZa6b", "nprQif"])
def test_every_other_billed_submit_is_refused(rpcid: str) -> None:
    err = edit_mod.edit_request_problem(rpcid, _freq(rpcid, []), workflow_id=_WF)
    assert isinstance(err, WireFormatError), rpcid


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rpcid": "fZytfe", "body": _freq("fZytfe", [])},
        {"rpcid": "jIps6", "body": _entry_body([]), "workflow_id": _MID},
        {
            "rpcid": "jIps6",
            "body": _entry_body([], aspect=None),
            "expected_aspect": Aspect.PORTRAIT,
        },
        {"rpcid": "jIps6", "body": _entry_body([]), "expected_aspect": Aspect.PORTRAIT},
        {
            "rpcid": "jIps6",
            "body": _entry_body([]),
            "expected_aspect": Aspect.PORTRAIT,
            "clip_editor": True,
        },
    ],
    ids=["wrong-rpc", "workflow", "unreadable-aspect", "aspect", "clip-editor-aspect"],
)
def test_no_edit_verdict_claims_the_request_never_reached_flow_1529(kwargs: dict[str, Any]) -> None:
    """#1529 item 5: an edit verdict raised for a request that left unguarded reads
    ``charged: maybe``, so its text must not say the request was refused before billing."""
    err = edit_mod.edit_request_problem(**{"workflow_id": _WF, **kwargs})
    assert err is not None
    assert "before Flow" not in err.detail
    assert "billed" not in err.detail


# --- the clip editor's own controls (live e2e on 2026-11-25: no jIps6 left the page) ---------


class _PickerPage:
    """A ``@`` picker that lists the fresh upload only from the *listed_from*-th poll on."""

    def __init__(self, names: list[str], *, listed_from: int) -> None:
        self.names = names
        self.listed_from = listed_from
        self.polls = 0
        self.chips = 0
        self.hidden: list[str] = []
        self.keyboard = MagicMock(type=AsyncMock(side_effect=self._typed), press=AsyncMock())

    async def _typed(self, text: str, **_kw: Any) -> None:
        if text == "@":
            self.polls += 1

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def evaluate(self, *_a: Any) -> None:
        return None

    def locator(self, sel: str) -> Any:
        page = self
        if edit_mod.PICKER_OPTION in sel:
            option = MagicMock(
                is_visible=AsyncMock(return_value=True),
                click=AsyncMock(side_effect=lambda **_k: setattr(page, "chips", 1)),
            )
            visible_only = sel.endswith(":visible")

            def texts() -> list[str]:
                listed = page.names if page.polls >= page.listed_from else []
                return listed if visible_only else [*page.hidden, *listed]

            return MagicMock(
                all_text_contents=AsyncMock(side_effect=texts), nth=MagicMock(return_value=option)
            )
        if sel == "chip":
            return MagicMock(count=AsyncMock(side_effect=lambda: page.chips))
        loc = MagicMock(count=AsyncMock(return_value=0), click=AsyncMock())
        loc.first = loc
        return loc


async def _attach(page: _PickerPage, query: str) -> None:
    await edit_mod._attach_by_click(
        page,  # type: ignore[arg-type]
        composer_selector="box",
        chip_selector="chip",
        query=query,
        media_id=_REF1,
        expect_count=1,
        what="reference image",
    )


@pytest.mark.asyncio
async def test_a_fresh_upload_is_awaited_until_the_picker_lists_it(clock: _Clock) -> None:
    """Live 2026-11-25: a just-uploaded reference was not listed for the first 3 tries."""
    page = _PickerPage(["ref-f823374b.png"], listed_from=6)
    await _attach(page, "ref-f823374b.png")
    assert page.chips == 1
    assert page.polls == 6


@pytest.mark.asyncio
async def test_an_upload_never_listed_times_out_naming_its_media_id(clock: _Clock) -> None:
    page = _PickerPage(["ref-f823374b.png"], listed_from=10_000)
    with pytest.raises(ReferenceNotFoundError, match=_REF1):
        await _attach(page, "ref-f823374b.png")
    assert clock.now >= edit_mod.VIDEO_INGEST_READY_BUDGET_S - 30


@pytest.mark.parametrize(
    ("query", "option"),
    [
        ("ref-215ca6ac.png", "ref-215ca6ac.png"),
        ("ref-215ca6ac.png", "ref-215ca6ac"),  # the option drops the extension
        ("source-11628e4b", "source-11628e4b.mp4"),  # the option adds one
        ("source-11628e4b", "source-11628e4b Video 0:08"),  # other words after it
        # Portuguese labels (AGENTS.md locale-invariance): nothing after the tag is read.
        ("source-5e66c86f", "source-5e66c86fVídeo"),
        ("ref-d56d9d65.png", "ref-d56d9d65.pngImagem"),
        ("ref-d56d9d65.png", "ref-d56d9d65Imagem"),
        # A space in the user's file name survives into the run-unique display name.
        ("Screen Recording-1a2b3c4d.mp4", "Screen Recording-1a2b3c4dVideo"),
        ("Screen Recording-1a2b3c4d", "screen recording-1a2b3c4d.mp4 Vídeo"),
        ("Ref-215CA6AC.PNG", "ref-215ca6ac.png"),  # case-insensitive
        # Live 2026-11-25: the name and a media-type label run together in the option text.
        ("source-5e66c86f", "source-5e66c86fVideo"),
        ("ref-d56d9d65.png", "ref-d56d9d65Image"),
        ("ref-d56d9d65.png", "ref-d56d9d65.png Image"),
        ("ref-d56d9d65.png", "ref-d56d9d65.pngImage"),  # the clip editor's asset browser
    ],
)
def test_an_option_names_the_upload_with_or_without_its_extension(query: str, option: str) -> None:
    assert edit_mod._names_option(query, option)


@pytest.mark.parametrize(
    "option",
    ["xref-215ca6ac.png", "ref-215ca6", "ref-215ca6ac0Image", "ref-215ca6acfImagem"],
)
def test_an_option_naming_another_upload_does_not_match(option: str) -> None:
    assert not edit_mod._names_option("ref-215ca6ac.png", option)


@pytest.mark.parametrize("option", ["source-5e66c86f0Video", "source-5e66c86faVídeo"])
def test_a_longer_token_before_the_label_does_not_match(option: str) -> None:
    assert not edit_mod._names_option("source-5e66c86f", option)


@pytest.mark.asyncio
async def test_a_timeout_lists_what_the_picker_offered(clock: _Clock) -> None:
    page = _PickerPage(["other-1.png", "x" * 80], listed_from=0)
    with pytest.raises(ReferenceNotFoundError, match="offered: 'other-1.png'") as info:
        await _attach(page, "ref-215ca6ac.png")
    assert "..." in info.value.detail


@pytest.mark.asyncio
async def test_the_picker_option_is_matched_as_a_whole_name(clock: _Clock) -> None:
    # The match ends at the run-unique tag: a longer tag is another upload.
    page = _PickerPage(["clip-1a2b3c4d5Video", "clip-1a2b3c4e.mp4"], listed_from=0)
    with pytest.raises(ReferenceNotFoundError, match="did not attach"):
        await _attach(page, "clip-1a2b3c4d")
    assert page.chips == 0
    # Two assets with exactly the name: ambiguous, refused rather than guessed.
    page = _PickerPage(["clip", "clip.mp4"], listed_from=0)
    with pytest.raises(ReferenceNotFoundError, match="lists 2 assets"):
        await _attach(page, "clip")


@pytest.mark.asyncio
async def test_a_selected_model_the_trigger_does_not_confirm_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trigger = MagicMock(text_content=AsyncMock(return_value="Veo 3.1 - Fast"))
    items = MagicMock(
        all_text_contents=AsyncMock(return_value=["Omni 1.2 Flash", "Veo 3.1 - Fast"]),
        nth=MagicMock(return_value=MagicMock(click=AsyncMock())),
    )
    monkeypatch.setattr(edit_mod, "_anchor", AsyncMock(return_value=trigger))
    monkeypatch.setattr(
        edit_mod, "_open_clip_editor_model_menu", AsyncMock(return_value=(trigger, items))
    )
    page = MagicMock(keyboard=MagicMock(press=AsyncMock()), wait_for_timeout=AsyncMock())
    with pytest.raises(UiSelectorDriftError, match="shows model"):
        await edit_mod._select_clip_editor_model(page, VideoModel.OMNI_1_2_FLASH)


@pytest.mark.asyncio
async def test_references_on_an_existing_clip_are_refused_before_anything(
    files: dict[str, Path], composer: MagicMock
) -> None:
    """Not ported to the clip editor yet: exit 11, charged no, no upload, no navigation."""
    with pytest.raises(ConfigurationError, match="not ported") as info:
        await _run(
            EditVideoRequest(prompt="g", source_media_id=_MID, reference_images=(files["ref"],))
        )
    assert info.value.charged == "no"
    assert "gflow data download" in (info.value.remediation_hint or "")
    composer.upload.assert_not_called()
    composer.ensure_editor_for.assert_not_called()
    edit_mod._source_clip.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_only_options_visible_in_the_open_pane_are_counted(clock: _Clock) -> None:
    """A hidden pane left by an earlier attempt must not make the name look ambiguous."""
    page = _PickerPage(["ref-d56d9d65.png"], listed_from=0)
    page.hidden = ["ref-d56d9d65.png"]  # the same option, still in a detached pane
    await _attach(page, "ref-d56d9d65.png")
    assert page.chips == 1


# --- the prompt box text, before the click (review 2026-11-25) ------------------------------


@pytest.mark.asyncio
async def test_a_prompt_box_that_does_not_hold_the_prompt_is_refused(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_require_prompt", ORIGINAL_REQUIRE_PROMPT)
    monkeypatch.setattr(edit_mod, "_prompt_text", AsyncMock(return_value="@ref-d56 golden glow"))
    with pytest.raises(UiSelectorDriftError, match="prompt box") as info:
        await _run(EditVideoRequest(prompt="golden glow", source_video=files["clip"]))
    assert info.value.charged == "no"
    composer.submit_and_observe.assert_not_called()


@pytest.mark.asyncio
async def test_the_prompt_box_is_checked_on_the_clip_editor_path_too(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_require_prompt", ORIGINAL_REQUIRE_PROMPT)
    monkeypatch.setattr(edit_mod, "_prompt_text", AsyncMock(return_value=""))
    with pytest.raises(UiSelectorDriftError, match="prompt box"):
        await _run(EditVideoRequest(prompt="add snow", source_media_id=_MID))
    composer.submit_and_observe.assert_not_called()


def test_an_aspect_the_clip_does_not_have_is_not_retryable() -> None:
    err = edit_mod.edit_request_problem(
        "jIps6",
        _entry_body([], aspect=2),
        workflow_id=_WF,
        expected_aspect=Aspect.PORTRAIT,
        clip_editor=True,
    )
    assert isinstance(err, FlowHostMigratedError)
    assert err.retryable is False
    assert err.next_action != "retry"


@pytest.mark.asyncio
async def test_the_prompt_box_holding_the_prompt_passes() -> None:
    page = MagicMock(evaluate=AsyncMock(return_value={"found": True, "text": "  golden\n glow "}))
    await ORIGINAL_REQUIRE_PROMPT(page, "box", "golden glow")


@pytest.mark.asyncio
async def test_a_missed_query_left_as_text_is_removed(clock: _Clock) -> None:
    page = MagicMock(
        evaluate=AsyncMock(return_value={"found": True, "text": "keep this @ref-d56d9d65.png"}),
        keyboard=MagicMock(press=AsyncMock()),
    )
    await edit_mod._remove_typed_query(page, "box", "@ref-d56d9d65.png")
    assert page.keyboard.press.await_count == len("@ref-d56d9d65.png")
    page.keyboard.press.reset_mock()
    page.evaluate = AsyncMock(return_value={"found": True, "text": "nothing typed"})
    await edit_mod._remove_typed_query(page, "box", "@ref-d56d9d65.png")
    page.keyboard.press.assert_not_called()


class _ListeningPage(_Page):
    def __init__(self) -> None:
        super().__init__()
        self.listeners: list[Any] = []

    def on(self, event: str, fn: Any) -> None:
        if event == "request":
            self.listeners.append(fn)

    def remove_listener(self, event: str, fn: Any) -> None:
        if event == "request":
            self.listeners.remove(fn)

    def leave(self) -> None:
        request = MagicMock(
            url="https://flow.google.com/data/batchexecute?rpcids=jIps6", post_data=""
        )
        for fn in list(self.listeners):
            fn(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("stray", [None, "composing", "at_gate", "after_click"])
async def test_a_stray_submit_overrules_a_video_edit_no_1968(
    composer: MagicMock, monkeypatch: pytest.MonkeyPatch, stray: str | None
) -> None:
    """The early-submit hold ends with preparation; a later stray is only watched."""
    from gflow_cli.errors import FlowAppError

    page = _ListeningPage()

    async def require_prompt(*_args: Any, **_kwargs: Any) -> None:  # the prompt is typed
        if stray == "composing":
            page.leave()

    async def observe(_page: Any, *, before_click: Any = None, **_kwargs: Any) -> Any:
        if stray == "at_gate":
            page.leave()
        if before_click is not None:
            before_click()
        if stray == "after_click":  # gflow's own submit
            page.leave()
        raise FlowAppError("the submit button went away", charged="no")

    monkeypatch.setattr(edit_mod, "_require_prompt", require_prompt)
    composer.submit_and_observe = observe

    with pytest.raises(FlowAppError) as info:
        await _run(EditVideoRequest(prompt="g", source_media_id=_MID), page)

    assert info.value.charged == ("maybe" if stray in ("composing", "at_gate") else "no")
    assert page.listeners == []


async def _observe_many(composer_mock: Any, page: Any, **kwargs: Any) -> list[GenerationRecord]:
    async def _run_session(**obs_kw: Any) -> list[GenerationRecord]:
        return await obs_mod.SubmitObserveMixin._observe_video_submits(composer_mock, **obs_kw)

    composer_mock._observe_video_submits = _run_session
    return await obs_mod.SubmitObserveMixin.submit_and_observe_many(composer_mock, page, **kwargs)


async def _observe_one(composer_mock: Any, page: Any, **kwargs: Any) -> GenerationRecord:
    async def _run_session(**obs_kw: Any) -> list[GenerationRecord]:
        return await obs_mod.SubmitObserveMixin._observe_video_submits(composer_mock, **obs_kw)

    composer_mock._observe_video_submits = _run_session
    return await obs_mod.SubmitObserveMixin.submit_and_observe(composer_mock, page, **kwargs)


def _wire_record(
    idx: int,
    *,
    status: int,
    url: str | None = None,
    error_pair: list[Any] | None = None,
    carry_ref: str | None = None,
) -> list[Any]:
    wf = f"{idx}" * 8 + "-6666-6666-6666-666666666666"
    mid = f"{idx}" * 8 + "-7777-7777-7777-777777777777"
    status_cell: list[Any] = [status] if error_pair is None else [status, error_pair]
    details: list[Any] = [None] * 14
    details[6] = [None, [[None, carry_ref]]] if carry_ref else None
    details[8] = status_cell
    details[13] = len(_MP4_BYTES) if status == 3 else None
    tail = [[None] * 8 + [url]] if url is not None else None
    return [wf, _PID, mid, None, None, details, None, tail]


def _reply(rpcid: str, inner: Any) -> str:
    row = ["wrb.fr", rpcid, json.dumps(inner), None, None, None, "generic"]
    return ")]}'\n" + json.dumps([row])


class _FakeRoute:
    def __init__(self) -> None:
        self.fell_back = False
        self.aborted = False

    async def fallback(self) -> None:
        self.fell_back = True

    async def abort(self, *_args: Any) -> None:
        self.aborted = True


class _FakeReq:
    def __init__(self, rpcid: str, body: str) -> None:
        self.url = f"https://flow.google.com/u/0/_/LabsUi/data/batchexecute?rpcids={rpcid}"
        self.post_data = body


class _FakeResp:
    def __init__(self, rpcid: str, body: str | None = None, *, req: Any = None) -> None:
        self.url = f"https://flow.google.com/u/0/_/LabsUi/data/batchexecute?rpcids={rpcid}"
        self._body = body
        self.request = req

    async def text(self) -> str:
        if self._body is None:
            raise RuntimeError("response body evicted")
        return self._body


class _SubmitPage:
    url = f"https://flow.google.com/project/{_PID}"

    def __init__(self) -> None:
        self._listeners: dict[str, list[Any]] = {}
        self.routes: list[Any] = []

    def on(self, event: str, cb: Any) -> None:
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event: str, cb: Any) -> None:
        cbs = self._listeners.get(event, [])
        if cb in cbs:
            cbs.remove(cb)

    def locator(self, _sel: str) -> _Loc:
        return _Loc(1)

    async def route(self, _glob: str, handler: Any) -> None:
        self.routes.append(handler)

    async def unroute(self, _glob: str, handler: Any) -> None:
        if handler in self.routes:
            self.routes.remove(handler)

    async def emit_request(self, req: _FakeReq) -> _FakeRoute:
        route = _FakeRoute()
        for handler in list(self.routes):
            await handler(route, req)
        for cb in list(self._listeners.get("request", [])):
            cb(req)
        return route

    async def emit_response(self, resp: _FakeResp) -> None:
        for cb in list(self._listeners.get("response", [])):
            await cb(resp)


@pytest.mark.asyncio
async def test_count_on_an_existing_clip_is_refused_before_any_click(
    composer: MagicMock,
) -> None:
    with pytest.raises(FlowHostMigratedError, match="count 2") as info:
        await _run(EditVideoRequest(prompt="g", source_media_id=_MID, count=2))
    assert info.value.charged == "no"
    edit_mod._source_clip.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_apply_main_edit_settings_selects_x4_count(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    composer_mock = MagicMock()
    pane = MagicMock()
    composer_mock._open_pane = AsyncMock(return_value=pane)
    composer_mock._select = AsyncMock()
    composer_mock._select_model = AsyncMock()
    composer_mock._close_pane = AsyncMock()
    page_arg = _Page()
    req = EditVideoRequest(prompt="glow", source_video=clip, count=4)
    quoted = await edit_mod._apply_main_edit_settings(
        composer_mock,
        page_arg,  # type: ignore[arg-type]
        req,
        quote=False,
    )
    assert quoted is None
    composer_mock._select.assert_any_await(page_arg, pane, axis="count", text="x4")


@pytest.mark.asyncio
async def test_local_edit_with_count_partial_failure_returns_four_variants(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    recs = [
        GenerationRecord("1" * 8 + "-wf", _PID, "1" * 8 + "-md", 4, error_message="unsafe"),
        GenerationRecord(
            "2" * 8 + "-wf", _PID, "2" * 8 + "-md", 3, video_url="https://flow-content.google/2.mp4"
        ),
        GenerationRecord("3" * 8 + "-wf", _PID, "3" * 8 + "-md", 4, error_message="dropped"),
        GenerationRecord(
            "4" * 8 + "-wf", _PID, "4" * 8 + "-md", 3, video_url="https://flow-content.google/4.mp4"
        ),
    ]
    observe_many = AsyncMock(return_value=recs)
    composer.submit_and_observe_many = observe_many
    res = await _run(
        EditVideoRequest(
            prompt="glow",
            source_video=files["clip"],
            reference_images=(files["ref"],),
            count=4,
        )
    )
    assert res.status.succeeded is True
    assert len(res.variants) == 4
    assert [v.status.succeeded for v in res.variants] == [False, True, False, True]
    assert composer.download.await_count == 2
    assert observe_many.await_args is not None
    assert observe_many.await_args.kwargs["expected_count"] == 4


@pytest.mark.asyncio
async def test_local_edit_with_count_all_failed_returns_failed_result(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    recs = [
        GenerationRecord(f"{i}" * 8 + "-wf", _PID, f"{i}" * 8 + "-md", 4, error_message=f"err {i}")
        for i in range(1, 5)
    ]
    composer.submit_and_observe_many = AsyncMock(return_value=recs)
    res = await _run(
        EditVideoRequest(
            prompt="glow",
            source_video=files["clip"],
            reference_images=(files["ref"],),
            count=4,
        )
    )
    assert res.status.succeeded is False
    assert len(res.variants) == 4
    composer.download.assert_not_called()


@pytest.mark.asyncio
async def test_finish_video_results_tolerates_partial_download_error_and_raises_on_total_loss(
    files: dict[str, Path],
) -> None:
    r1 = GenerationRecord("1" * 8 + "-wf", _PID, "1" * 8 + "-md", 3, video_url="https://x/1.mp4")
    r2 = GenerationRecord("2" * 8 + "-wf", _PID, "2" * 8 + "-md", 3, video_url="https://x/2.mp4")
    fake_composer = MagicMock()
    signed_url_error = RuntimeError("failed at https://x/video?X-Goog-Signature=abc")
    fake_composer.download = AsyncMock(side_effect=[signed_url_error, files["out"]])
    res = await multi_mod.finish_video_results(
        fake_composer,
        _Page(),  # type: ignore[arg-type]
        [r1, r2],
        project_id=_PID,
        quoted_credits=20,
        save=AsyncMock(),
        download=True,
    )
    assert res.status.succeeded is True
    assert [v.status.succeeded for v in res.variants] == [True, True]
    assert [v.local_path is not None and v.download_error is None for v in res.variants] == [
        False,
        True,
    ]
    assert res.variants[0].download_error is not None
    assert "X-Goog-Signature=abc" not in res.variants[0].download_error
    assert res.variants[0].status.error_message is None

    fake_composer.download = AsyncMock(side_effect=RuntimeError("down"))
    with pytest.raises(RuntimeError, match="down") as info:
        await multi_mod.finish_video_results(
            fake_composer,
            _Page(),  # type: ignore[arg-type]
            [r1, r2],
            project_id=_PID,
            quoted_credits=20,
            save=AsyncMock(),
            download=True,
        )
    assert getattr(info.value, "completed_media_ids", None) == [r1.media_id, r2.media_id]


@pytest.mark.asyncio
async def test_multi_submit_four_records_and_partial_failure_settles() -> None:
    page = _SubmitPage()
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(return_value=None)
    started: list[str] = []

    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]
    req_body = _freq("jIps6", [[entry] * 4])
    submit_reply = _reply("jIps6", [_wire_record(i, status=6) for i in range(1, 5)])
    poll_reply = _reply(
        "jwpduf",
        [
            _wire_record(1, status=4, error_pair=[13, "SAFETY"]),
            _wire_record(2, status=3, url="https://flow-content.google/2.mp4"),
            _wire_record(3, status=4, error_pair=[13, "BUSY"]),
            _wire_record(4, status=3, url="https://flow-content.google/4.mp4"),
        ],
    )

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", req_body)
            route = await page.emit_request(req)
            assert route.fell_back is True
            await page.emit_response(_FakeResp("jIps6", submit_reply, req=req))
            await asyncio.sleep(0)
            await page.emit_response(_FakeResp("jwpduf", poll_reply))

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    recs = await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=4,
        poll_timeout_s=5.0,
        on_started=lambda s: started.append(s.media_id),
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid,
            body,
            workflow_id=_WF,
            expected_reference_ids=(_REF1,),
            expected_count=4,
        ),
        adopt_ids=(_REF1,),
    )
    assert len(started) == 4
    assert [r.status for r in recs] == [4, 3, 4, 3]
    assert recs[0].failure_message == "Flow failed the generation (code 13): SAFETY"
    assert recs[1].video_url == "https://flow-content.google/2.mp4"
    assert recs[3].video_url == "https://flow-content.google/4.mp4"


@pytest.mark.asyncio
async def test_multi_submit_staggered_posts_and_listing_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.05)
    monkeypatch.setattr(obs_mod, "RESULT_URL_GRACE_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_REREAD_INTERVAL_S", 0.02)

    page = _SubmitPage()
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(
        return_value=[
            _wire_record(1, status=3, url="https://flow-content.google/1.mp4"),
            _wire_record(2, status=4, error_pair=[13, "MODERATION"]),
        ]
    )

    body1 = _freq(
        "jIps6",
        [[[[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]]],
    )
    reply1 = _reply("jIps6", [_wire_record(1, status=6)])
    reply2 = _reply("jIps6", [_wire_record(2, status=6)])

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            for rep in (reply1, reply2):
                req = _FakeReq("jIps6", body1)
                route = await page.emit_request(req)
                assert route.fell_back is True
                await page.emit_response(_FakeResp("jIps6", rep, req=req))
            await asyncio.sleep(0)
            await page.emit_response(_FakeResp("jwpduf", None))  # evicted body -> Zzl0ze recovery

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    recs = await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=4,
        poll_timeout_s=5.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid,
            body,
            workflow_id=_WF,
            expected_reference_ids=(_REF1,),
            expected_count=4,
        ),
    )
    assert len(recs) == 2
    assert recs[0].is_done and recs[0].video_url is None  # listing URL stripped cleanly
    assert recs[1].is_failed
    assert recs[1].failure_message == "Flow failed the generation (code 13): MODERATION"


@pytest.mark.asyncio
async def test_multi_submit_partial_timeout_preserves_settled_and_zero_settled_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 0.01)

    async def run_case(settle_first: bool) -> list[GenerationRecord]:
        page = _SubmitPage()
        composer_mock = MagicMock()
        composer_mock._await_submit_enabled = AsyncMock()
        composer_mock._read_listing = AsyncMock(return_value=None)
        body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])
        submit_reply = _reply("jIps6", [_wire_record(1, status=6), _wire_record(2, status=6)])

        async def fake_click(*_a: Any, **_kw: Any) -> None:
            async def drive() -> None:
                req = _FakeReq("jIps6", body)
                await page.emit_request(req)
                await page.emit_response(_FakeResp("jIps6", submit_reply, req=req))
                if settle_first:
                    await page.emit_response(
                        _FakeResp(
                            "jwpduf",
                            _reply("jwpduf", [_wire_record(1, status=3, url="https://x/1.mp4")]),
                        )
                    )

            asyncio.create_task(drive())

        composer_mock._click = AsyncMock(side_effect=fake_click)
        return await _observe_many(
            composer_mock,
            page,  # type: ignore[arg-type]
            expected_count=2,
            poll_timeout_s=0.05,
            on_started=None,
            project_id=_PID,
            submit_rpcs=("jIps6",),
        )

    partial = await run_case(settle_first=True)
    assert [r.status for r in partial] == [3, 6]
    assert partial[1].is_done is False
    assert partial[1].is_failed is False
    assert partial[1].is_running is True
    assert partial[1].error_message is None

    with pytest.raises(TransportTimeoutError):
        await run_case(settle_first=False)


@pytest.mark.asyncio
async def test_multi_status_watch_clears_settled_event_for_new_pending_variant() -> None:
    watch = multi_mod._MultiStatusWatch(asyncio.get_running_loop())
    done_rec = GenerationRecord(
        "1" * 8 + "-wf", _PID, "1" * 8 + "-md", 3, video_url="https://x/1.mp4"
    )
    watch.register([done_rec])
    assert watch.all_settled_event.is_set()
    running_rec = GenerationRecord("2" * 8 + "-wf", _PID, "2" * 8 + "-md", 6)
    watch.register([running_rec])
    assert not watch.all_settled
    assert not watch.all_settled_event.is_set()
    # wait_until with an unset event must block until timeout instead of waking immediately.
    start = asyncio.get_running_loop().time()
    await watch.wait_until(asyncio.Event(), multi_mod.time.monotonic() + 0.03)
    assert asyncio.get_running_loop().time() - start >= 0.02


@pytest.mark.asyncio
async def test_multi_submit_unreadable_sibling_reply_preserves_acknowledged_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.03)
    page = _SubmitPage()
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(return_value=None)
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])
    reply1 = _reply("jIps6", [_wire_record(1, status=3, url="https://x/1.mp4")])

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body)
            await page.emit_request(r1)
            await page.emit_response(_FakeResp("jIps6", reply1, req=r1))
            r2 = _FakeReq("jIps6", body)
            await page.emit_request(r2)
            await page.emit_response(_FakeResp("jIps6", None, req=r2))  # sibling unreadable

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    recs = await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=2,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(),  # no-ref submit!
    )
    assert [r.media_id for r in recs] == ["1" * 8 + "-7777-7777-7777-777777777777"]
    assert recs[0].video_url == "https://x/1.mp4"


@pytest.mark.asyncio
async def test_multi_submit_entry_budget_allows_split_and_refuses_excess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.02)
    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]
    body_2 = _freq("jIps6", [[entry] * 2])
    body_3 = _freq("jIps6", [[entry] * 3])

    def make_composer() -> MagicMock:
        comp = MagicMock()
        comp._await_submit_enabled = AsyncMock()
        comp._read_listing = AsyncMock(return_value=None)
        return comp

    # Case 1: 2 + 2 split stays within budget (4) and returns all 4 settled clips.
    page_split = _SubmitPage()
    comp_split = make_composer()
    split_routes: list[bool] = []
    reply_12 = _reply(
        "jIps6",
        [
            _wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1),
            _wire_record(2, status=3, url="https://x/2.mp4", carry_ref=_REF1),
        ],
    )
    reply_34 = _reply(
        "jIps6",
        [
            _wire_record(3, status=3, url="https://x/3.mp4", carry_ref=_REF1),
            _wire_record(4, status=3, url="https://x/4.mp4", carry_ref=_REF1),
        ],
    )

    async def click_split(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body_2)
            route1 = await page_split.emit_request(r1)
            r2 = _FakeReq("jIps6", body_2)
            route2 = await page_split.emit_request(r2)
            split_routes.extend([route1.fell_back, route2.fell_back])
            await page_split.emit_response(_FakeResp("jIps6", reply_12, req=r1))
            await page_split.emit_response(_FakeResp("jIps6", reply_34, req=r2))

        asyncio.create_task(drive())

    comp_split._click = AsyncMock(side_effect=click_split)
    split_recs = await _observe_many(
        comp_split,
        page_split,  # type: ignore[arg-type]
        expected_count=4,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid, body, workflow_id=_WF, expected_reference_ids=(_REF1,), expected_count=4
        ),
        entry_counter=edit_mod.edit_request_entry_count,
        adopt_ids=(_REF1,),
    )
    assert split_routes == [True, True]
    assert [r.media_id for r in split_recs] == [
        f"{i}" * 8 + "-7777-7777-7777-777777777777" for i in range(1, 5)
    ]

    # Case 2: 3 + 2 exceeds budget (5 > 4); r2 is aborted, r1's 3 paid clips still finish.
    page_excess = _SubmitPage()
    comp_excess = make_composer()
    excess_flags: list[bool] = []
    reply_123 = _reply(
        "jIps6",
        [
            _wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1),
            _wire_record(2, status=3, url="https://x/2.mp4", carry_ref=_REF1),
            _wire_record(3, status=3, url="https://x/3.mp4", carry_ref=_REF1),
        ],
    )

    async def click_excess(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body_3)
            route1 = await page_excess.emit_request(r1)
            await page_excess.emit_response(_FakeResp("jIps6", reply_123, req=r1))
            r2 = _FakeReq("jIps6", body_2)
            route2 = await page_excess.emit_request(r2)
            excess_flags.extend([route1.fell_back, route2.aborted])

        asyncio.create_task(drive())

    comp_excess._click = AsyncMock(side_effect=click_excess)
    excess_recs = await _observe_many(
        comp_excess,
        page_excess,  # type: ignore[arg-type]
        expected_count=4,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid, body, workflow_id=_WF, expected_reference_ids=(_REF1,), expected_count=4
        ),
        entry_counter=edit_mod.edit_request_entry_count,
        adopt_ids=(_REF1,),
    )
    assert excess_flags == [True, True]
    assert [r.media_id for r in excess_recs] == [
        f"{i}" * 8 + "-7777-7777-7777-777777777777" for i in range(1, 4)
    ]


@pytest.mark.asyncio
async def test_multi_submit_lost_reply_adopts_from_status_after_listing_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(obs_mod, "SUBMIT_REPLY_BUDGET_S", 0.02)
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 0.01)

    page = _SubmitPage()
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(return_value=None)  # listing misses!
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", body)
            await page.emit_request(req)
            await page.emit_response(_FakeResp("jIps6", None, req=req))
            await asyncio.sleep(0.05)  # arrives after listing miss, still before poll_timeout_s!
            await page.emit_response(
                _FakeResp(
                    "jwpduf",
                    _reply(
                        "jwpduf",
                        [
                            _wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1),
                            _wire_record(2, status=3, url="https://x/2.mp4", carry_ref=_REF1),
                        ],
                    ),
                )
            )

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    recs = await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]


@pytest.mark.asyncio
async def test_multi_submit_partial_grace_capped_by_poll_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 5.0)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 5.0)

    page = _SubmitPage()
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(return_value=None)
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])
    reply1 = _reply("jIps6", [_wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1)])

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body)
            await page.emit_request(r1)
            await asyncio.sleep(0.02)
            await page.emit_response(_FakeResp("jIps6", reply1, req=r1))

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    start = asyncio.get_running_loop().time()
    recs = await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=2,
        poll_timeout_s=0.08,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    elapsed = asyncio.get_running_loop().time() - start
    assert elapsed < 0.5
    assert [r.media_id for r in recs] == ["1" * 8 + "-7777-7777-7777-777777777777"]


@pytest.mark.asyncio
async def test_remote_started_checkpoint_accumulates_ids_and_total_dl_loss_keeps_completed_only(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoints: list[Any] = []
    recs = [
        GenerationRecord("1" * 8 + "-wf", _PID, "1" * 8 + "-md", 4, error_message="unsafe"),
        GenerationRecord(
            "2" * 8 + "-wf", _PID, "2" * 8 + "-md", 3, video_url="https://flow-content.google/2.mp4"
        ),
    ]

    async def fake_observe(*_a: Any, **kwargs: Any) -> list[GenerationRecord]:
        on_started = kwargs["on_started"]
        on_started(
            VideoStarted(
                media_id="1" * 8 + "-md",
                project_id=_PID,
                flow_operation_id="1" * 8 + "-wf",
                workflow_id="1" * 8 + "-wf",
            )
        )
        on_started(
            VideoStarted(
                media_id="2" * 8 + "-md",
                project_id=_PID,
                flow_operation_id="2" * 8 + "-wf",
                workflow_id="2" * 8 + "-wf",
            )
        )
        return recs

    composer.submit_and_observe_many = fake_observe
    composer.download = AsyncMock(side_effect=FlowApiError("download broke", retryable=True))
    with pytest.raises(FlowApiError, match="download broke") as info:
        await edit_mod._submit_edit_and_finish(
            composer,
            _Page(),  # type: ignore[arg-type]
            EditVideoRequest(prompt="glow", source_video=files["clip"], count=2),
            (_WF, (_REF1,), 20),
            project_id=_PID,
            clip_editor=False,
            save=AsyncMock(),
            poll_timeout_s=5.0,
            download=True,
            on_started=None,
            on_checkpoint=checkpoints.append,
        )
    remote_cps = [c for c in checkpoints if c.phase == "remote_started"]
    assert remote_cps[-1].media_ids == ("1" * 8 + "-md", "2" * 8 + "-md")
    assert remote_cps[-1].workflow_ids == ("1" * 8 + "-wf", "2" * 8 + "-wf")
    assert getattr(info.value, "completed_media_ids", None) == ["2" * 8 + "-md"]
    assert info.value.retryable is False
    assert info.value.charged == "maybe"
    assert info.value.next_action == "reconcile"


class _UnhashableReq(_FakeReq):
    def __eq__(self, _other: object) -> bool:
        return False


def _batch_freq(*frames: tuple[str, Any]) -> str:
    outer = [[rpcid, json.dumps(inner), None, "generic"] for rpcid, inner in frames]
    return f"f.req={json.dumps([outer])}"


def _refusal_reply(rpcid: str) -> str:
    row = [
        "wrb.fr",
        rpcid,
        None,
        None,
        None,
        [
            7,
            "refused",
            [["type.googleapis.com/google.rpc.ErrorInfo", ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]],
        ],
        "generic",
    ]
    return ")]}'\n" + json.dumps([row])


@pytest.mark.asyncio
async def test_batched_edit_submit_behind_other_rpc_and_wrong_submit_alongside_edit() -> None:
    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]

    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)
    batch_body = _batch_freq(("otherRpc", [1]), ("jIps6", [[entry] * 2]))
    batch_reply = ")]}'\n" + json.dumps(
        [
            ["wrb.fr", "otherRpc", "[]", None, None, None, "generic"],
            [
                "wrb.fr",
                "jIps6",
                json.dumps(
                    [
                        _wire_record(1, status=3, url="https://x/1.mp4"),
                        _wire_record(2, status=3, url="https://x/2.mp4"),
                    ]
                ),
                None,
                None,
                None,
                "generic",
            ],
        ]
    )

    async def click_ok(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("otherRpc,jIps6", batch_body)
            route = await page.emit_request(req)
            assert route.fell_back is True
            await page.emit_response(_FakeResp("otherRpc,jIps6", batch_reply, req=req))

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_ok)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid, body, workflow_id=_WF, expected_reference_ids=(_REF1,), expected_count=2
        ),
        entry_counter=edit_mod.edit_request_entry_count,
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]

    bad_page = _SubmitPage()
    comp_bad = MagicMock()
    comp_bad._await_submit_enabled = AsyncMock()
    comp_bad._read_listing = AsyncMock(return_value=None)
    bad_body = _batch_freq(("jIps6", [[entry]]), ("YhhmEf", ["wrong"]))

    async def click_bad(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6,YhhmEf", bad_body)
            route = await bad_page.emit_request(req)
            assert route.aborted is True

        asyncio.create_task(drive())

    comp_bad._click = AsyncMock(side_effect=click_bad)
    with pytest.raises(WireFormatError, match="YhhmEf"):
        await _observe_many(
            comp_bad,
            bad_page,
            expected_count=1,
            poll_timeout_s=1.0,
            on_started=None,
            project_id=_PID,
            submit_rpcs=("jIps6",),
            request_check=lambda rpcid, body: edit_mod.edit_request_problem(
                rpcid, body, workflow_id=_WF, expected_reference_ids=(_REF1,), expected_count=1
            ),
            entry_counter=edit_mod.edit_request_entry_count,
        )


@pytest.mark.asyncio
async def test_split_post_out_of_order_replies_and_unhashable_requests_preserve_submit_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.05)
    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]
    body_1 = _freq("jIps6", [[entry]])
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)

    async def click_ooo(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _UnhashableReq("jIps6", body_1)
            r2 = _UnhashableReq("jIps6", body_1)
            await page.emit_request(r1)
            await page.emit_request(r2)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(2, status=3, url="https://x/2.mp4")]),
                    req=r2,
                )
            )
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(1, status=3, url="https://x/1.mp4")]),
                    req=r1,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_ooo)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        request_check=lambda rpcid, body: edit_mod.edit_request_problem(
            rpcid, body, workflow_id=_WF, expected_reference_ids=(_REF1,), expected_count=2
        ),
        entry_counter=edit_mod.edit_request_entry_count,
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]


@pytest.mark.asyncio
async def test_split_post_first_refused_while_sibling_in_flight_and_lost_sibling_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(obs_mod, "SUBMIT_REPLY_BUDGET_S", 0.05)
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 0.01)
    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]
    body_1 = _freq("jIps6", [[entry]])

    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)

    async def click_recover(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body_1)
            r2 = _FakeReq("jIps6", body_1)
            await page.emit_request(r1)
            await page.emit_request(r2)
            await page.emit_response(_FakeResp("jIps6", _refusal_reply("jIps6"), req=r1))
            await asyncio.sleep(0.01)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(2, status=3, url="https://x/2.mp4")]),
                    req=r2,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_recover)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == ["2" * 8 + "-7777-7777-7777-777777777777"]

    page_lost = _SubmitPage()
    comp_lost = MagicMock()
    comp_lost._await_submit_enabled = AsyncMock()
    comp_lost._read_listing = AsyncMock(return_value=None)

    async def click_lost(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body_1)
            r2 = _FakeReq("jIps6", body_1)
            await page_lost.emit_request(r1)
            await page_lost.emit_request(r2)
            await page_lost.emit_response(_FakeResp("jIps6", _refusal_reply("jIps6"), req=r1))
            await page_lost.emit_response(_FakeResp("jIps6", None, req=r2))

        asyncio.create_task(drive())

    comp_lost._click = AsyncMock(side_effect=click_lost)
    with pytest.raises(TransportTimeoutError, match="unreadable"):
        await _observe_many(
            comp_lost,
            page_lost,
            expected_count=2,
            poll_timeout_s=0.1,
            on_started=None,
            project_id=_PID,
            submit_rpcs=("jIps6",),
            adopt_ids=(_REF1,),
        )


@pytest.mark.asyncio
async def test_late_split_post_arriving_after_partial_grace_still_observed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.01)
    monkeypatch.setattr(obs_mod, "SUBMIT_REPLY_BUDGET_S", 0.5)
    entry = [[None, _WF], None, "macaron_cookie_edit", 2, None, None, None, None, [[None, _REF1]]]
    body_1 = _freq("jIps6", [[entry]])
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)

    async def click_late(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body_1)
            r2 = _FakeReq("jIps6", body_1)
            await page.emit_request(r1)
            await page.emit_request(r2)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(1, status=3, url="https://x/1.mp4")]),
                    req=r1,
                )
            )
            await asyncio.sleep(0.04)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(2, status=3, url="https://x/2.mp4")]),
                    req=r2,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_late)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]


@pytest.mark.asyncio
async def test_sibling_lost_reply_keeps_adoption_open_after_partial_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 0.02)
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(
        side_effect=[
            [_wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1)],
            [
                _wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1),
                _wire_record(2, status=3, url="https://x/2.mp4", carry_ref=_REF1),
            ],
        ]
    )
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])

    async def click_adopt(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body)
            r2 = _FakeReq("jIps6", body)
            await page.emit_request(r1)
            await page.emit_request(r2)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply(
                        "jIps6", [_wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1)]
                    ),
                    req=r1,
                )
            )
            await page.emit_response(_FakeResp("jIps6", None, req=r2))

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_adopt)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]


@pytest.mark.asyncio
async def test_finish_variant_maps_non_terminal_to_active_or_pending_without_error(
    files: dict[str, Path],
) -> None:
    r_done = GenerationRecord(
        "1" * 8 + "-wf", _PID, "1" * 8 + "-md", 3, video_url="https://x/1.mp4"
    )
    r_run = GenerationRecord("2" * 8 + "-wf", _PID, "2" * 8 + "-md", STATUS_RUNNING)
    r_pend = GenerationRecord("3" * 8 + "-wf", _PID, "3" * 8 + "-md", STATUS_SUBMITTED)
    fake_composer = MagicMock()
    fake_composer.download = AsyncMock(return_value=files["out"])

    res = await multi_mod.finish_video_results(
        fake_composer,
        _Page(),  # type: ignore[arg-type]
        [r_done, r_run, r_pend],
        project_id=_PID,
        quoted_credits=20,
        save=AsyncMock(),
        download=True,
    )
    assert [v.status.status for v in res.variants] == [
        "MEDIA_GENERATION_STATUS_SUCCESSFUL",
        "MEDIA_GENERATION_STATUS_ACTIVE",
        "MEDIA_GENERATION_STATUS_PENDING",
    ]
    assert [v.status.is_terminal for v in res.variants] == [True, False, False]
    assert all(v.status.error_message is None for v in res.variants)


@pytest.mark.asyncio
async def test_read_project_listing_single_deadline_bounds_new_page_and_goto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_timeouts: list[float] = []
    tab = MagicMock()
    tab.on = MagicMock()
    tab.close = AsyncMock()

    async def slow_goto(_url: str, *, wait_until: str, timeout: float) -> None:
        del wait_until
        observed_timeouts.append(timeout)
        try:
            await asyncio.wait_for(asyncio.sleep(0.15), timeout=timeout / 1000.0)
        except TimeoutError as exc:
            raise PlaywrightTimeoutError("goto timed out") from exc

    tab.goto = AsyncMock(side_effect=slow_goto)

    async def slow_new_page() -> Any:
        await asyncio.sleep(0.05)
        return tab

    context = MagicMock()
    context.new_page = slow_new_page
    page = MagicMock(context=context)

    start = asyncio.get_running_loop().time()
    res = await obs_mod.read_project_listing(page, _PID, budget_s=0.09)
    elapsed = asyncio.get_running_loop().time() - start
    assert res is None
    assert elapsed < 0.25
    assert observed_timeouts and observed_timeouts[0] < 90.0
    tab.close.assert_awaited()

    # Budget consumed inside new_page() must skip tab.goto() and still close the tab.
    now = [100.0]
    monkeypatch.setattr(obs_mod.time, "monotonic", lambda: now[0])
    tab2 = MagicMock()
    tab2.on = MagicMock()
    tab2.close = AsyncMock()
    tab2.goto = AsyncMock()

    async def exhausting_new_page() -> Any:
        now[0] = 100.05
        return tab2

    context2 = MagicMock()
    context2.new_page = exhausting_new_page
    res2 = await obs_mod.read_project_listing(MagicMock(context=context2), _PID, budget_s=0.04)
    assert res2 is None
    tab2.goto.assert_not_awaited()
    tab2.close.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 4])
@pytest.mark.parametrize("stray", ["at_gate", "after_click"])
async def test_stray_submit_overruled_around_click_for_single_and_multi_edit(
    files: dict[str, Path],
    composer: MagicMock,
    count: int,
    stray: str,
) -> None:
    from gflow_cli.errors import FlowAppError

    page = _ListeningPage()

    async def observe(_page: Any, *, before_click: Any = None, **_kwargs: Any) -> Any:
        if stray == "at_gate":
            page.leave()
        if before_click is not None:
            before_click()
        if stray == "after_click":
            page.leave()
        raise FlowAppError("the submit button went away", charged="no")

    if count > 1:
        composer.submit_and_observe_many = observe
    else:
        composer.submit_and_observe = observe

    with pytest.raises(FlowAppError) as info:
        await _run(
            EditVideoRequest(
                prompt="glow",
                source_video=files["clip"],
                reference_images=(files["ref"],),
                count=count,
            ),
            page,
        )

    assert info.value.charged == ("maybe" if stray == "at_gate" else "no")
    assert page.listeners == []


@pytest.mark.asyncio
async def test_unconfirmed_route_abort_failure_and_stall_stay_maybe_reconcile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FailingAbortRoute(_FakeRoute):
        async def abort(self, *_args: Any) -> None:
            raise RuntimeError("target closed")

    loop = asyncio.get_running_loop()
    route_error: asyncio.Future[Any] = loop.create_future()
    pending_aborts: list[Any] = []
    aborts_settled = asyncio.Event()
    aborts_settled.set()
    refusal = WireFormatError(detail="bad submit", route="batchexecute:jIps6")
    refusal.charged, refusal.next_action, refusal.retryable = "no", "retry", True
    with pytest.raises(RuntimeError, match="target closed"):
        await multi_mod._abort_refused(
            _FailingAbortRoute(), route_error, refusal, pending_aborts, aborts_settled
        )
    assert route_error.done() and route_error.result() is refusal
    assert refusal.charged == "maybe"
    assert refusal.next_action == "reconcile"
    assert refusal.retryable is False
    assert refusal.remediation_hint == obs_mod.ABORT_UNCONFIRMED
    assert pending_aborts == []
    assert aborts_settled.is_set()

    # In-flight route.abort() that stalls beyond GUARD_JUDGE_WAIT_S after a real submit left
    # stays non-retryable with charged="maybe" and is raised naming completed media IDs.
    monkeypatch.setattr(obs_mod, "GUARD_JUDGE_WAIT_S", 0.02)

    class _StallAbortPage(_SubmitPage):
        def __init__(self, release: asyncio.Event) -> None:
            super().__init__()
            self.release = release
            self.abort_tasks: list[asyncio.Task[Any]] = []

        async def start_stalled_abort(self, req: _FakeReq) -> None:
            route = _FakeRoute()

            async def stalled_abort(*_a: Any) -> None:
                await self.release.wait()

            route.abort = stalled_abort  # type: ignore[method-assign]
            for handler in list(self.routes):
                self.abort_tasks.append(asyncio.create_task(handler(route, req)))
            await asyncio.sleep(0)

    release = asyncio.Event()
    page = _StallAbortPage(release)
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)
    comp._await_terminal = AsyncMock()
    good_body = _edit_body(refs=())
    bad_body = _freq("jIps6", [["wrong"]])

    async def click_with_stalled_stray(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            good_req = _FakeReq("jIps6", good_body)
            route = await page.emit_request(good_req)
            assert route.fell_back is True
            bad_req = _FakeReq("jIps6", bad_body)
            await page.start_stalled_abort(bad_req)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(1, status=3, url="https://x/1.mp4")]),
                    req=good_req,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_with_stalled_stray)
    try:
        with pytest.raises(WireFormatError) as err_info:
            await _observe_many(
                comp,
                page,
                expected_count=1,
                poll_timeout_s=1.0,
                on_started=None,
                project_id=_PID,
                submit_rpcs=("jIps6",),
                request_check=lambda _rpcid, body: (
                    WireFormatError(detail="stray bad") if "wrong" in body else None
                ),
            )
    finally:
        release.set()
        for t in page.abort_tasks:
            await t
    assert err_info.value.charged == "maybe"
    assert err_info.value.next_action == "reconcile"
    assert err_info.value.retryable is False
    assert err_info.value.remediation_hint == obs_mod.ABORT_UNCONFIRMED
    assert multi_mod.ABORTED_NOTE not in err_info.value.detail
    assert getattr(err_info.value, "completed_media_ids", None) == [
        "1" * 8 + "-7777-7777-7777-777777777777"
    ]


@pytest.mark.asyncio
async def test_first_refusal_waits_for_abort_before_claiming_retry_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(obs_mod, "GUARD_JUDGE_WAIT_S", 0.01)
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)
    comp._await_terminal = AsyncMock()
    release = asyncio.Event()

    async def click(*_args: Any, **_kwargs: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", _freq("jIps6", [["wrong"]]))
            route = _FakeRoute()

            async def stalled_abort(*_args: Any) -> None:
                await release.wait()

            route.abort = stalled_abort  # type: ignore[method-assign]
            for handler in list(page.routes):
                asyncio.create_task(handler(route, req))
            await asyncio.sleep(0)

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click)
    try:
        with pytest.raises(WireFormatError) as info:
            await _observe_many(
                comp,
                page,
                expected_count=1,
                poll_timeout_s=1.0,
                on_started=None,
                project_id=_PID,
                submit_rpcs=("jIps6",),
                request_check=lambda *_args: WireFormatError(detail="bad submit"),
            )
    finally:
        release.set()
    assert info.value.charged == "maybe"
    assert info.value.next_action == "reconcile"


@pytest.mark.asyncio
async def test_single_submit_refusal_with_pending_abort_is_not_retry_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(obs_mod, "GUARD_JUDGE_WAIT_S", 0.01)
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    release = asyncio.Event()
    task: asyncio.Task[Any] | None = None

    async def click(*_args: Any, **_kwargs: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", _freq("jIps6", [["wrong"]]))
            route = _FakeRoute()

            async def stalled_abort(*_args: Any) -> None:
                await release.wait()

            route.abort = stalled_abort  # type: ignore[method-assign]
            for handler in list(page.routes):
                await handler(route, req)

        nonlocal task
        task = asyncio.create_task(drive())
        await asyncio.sleep(0)

    comp._click = AsyncMock(side_effect=click)
    try:
        with pytest.raises(WireFormatError) as info:
            await _observe_one(
                comp,
                page,
                poll_timeout_s=1.0,
                on_started=None,
                project_id=_PID,
                submit_rpcs=("jIps6",),
                request_check=lambda *_args: WireFormatError(detail="bad submit"),
            )
    finally:
        release.set()
        if task is not None:
            await task
    assert info.value.charged == "maybe"
    assert info.value.next_action == "reconcile"
    assert info.value.retryable is False


@pytest.mark.asyncio
async def test_listing_recovery_discovers_running_variant_and_resumes_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(multi_mod, "_PARTIAL_SUBMIT_GRACE_S", 0.01)
    monkeypatch.setattr(obs_mod, "LISTING_READ_BUDGET_S", 0.02)
    monkeypatch.setattr(obs_mod, "LISTING_REREAD_INTERVAL_S", 0.01)
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    listing_read_done = asyncio.Event()

    async def fake_read_listing(*_a: Any, **_kw: Any) -> list[Any]:
        listing_read_done.set()
        return [
            _wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1),
            _wire_record(2, status=STATUS_RUNNING, carry_ref=_REF1),
        ]

    comp._read_listing = AsyncMock(side_effect=fake_read_listing)
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])

    async def click_discover_running(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            r1 = _FakeReq("jIps6", body)
            r2 = _FakeReq("jIps6", body)
            await page.emit_request(r1)
            await page.emit_request(r2)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply(
                        "jIps6", [_wire_record(1, status=3, url="https://x/1.mp4", carry_ref=_REF1)]
                    ),
                    req=r1,
                )
            )
            await page.emit_response(_FakeResp("jIps6", None, req=r2))
            await listing_read_done.wait()
            await asyncio.sleep(0.01)
            await page.emit_response(
                _FakeResp(
                    "jwpduf", _reply("jwpduf", [_wire_record(2, status=3, url="https://x/2.mp4")])
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_discover_running)
    recs = await _observe_many(
        comp,
        page,
        expected_count=2,
        poll_timeout_s=1.0,
        on_started=None,
        project_id=_PID,
        submit_rpcs=("jIps6",),
        adopt_ids=(_REF1,),
    )
    assert [r.media_id for r in recs] == [
        "1" * 8 + "-7777-7777-7777-777777777777",
        "2" * 8 + "-7777-7777-7777-777777777777",
    ]
    assert recs[1].is_done and recs[1].video_url == "https://x/2.mp4"


@pytest.mark.asyncio
async def test_failed_async_on_started_surfaces_from_multi_submit() -> None:
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)
    body = _edit_body(refs=())

    async def bad_started(_started: VideoStarted) -> None:
        raise RuntimeError("on_started persistence boom")

    async def click_ok(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", body)
            await page.emit_request(req)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply(
                        "jIps6",
                        [
                            _wire_record(1, status=3, url="https://x/1.mp4"),
                            _wire_record(2, status=3, url="https://x/2.mp4"),
                        ],
                    ),
                    req=req,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click_ok)
    with pytest.raises(RuntimeError, match="on_started persistence boom"):
        await _observe_many(
            comp,
            page,
            expected_count=2,
            poll_timeout_s=1.0,
            on_started=bad_started,
            project_id=_PID,
            submit_rpcs=("jIps6",),
        )


@pytest.mark.asyncio
async def test_failed_started_callback_waits_for_siblings_before_raising() -> None:
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)
    sibling_finished = asyncio.Event()

    async def on_started(started: VideoStarted) -> None:
        if started.media_id.startswith("1"):
            raise RuntimeError("first callback failed")
        await asyncio.sleep(0.02)
        sibling_finished.set()

    async def click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", _edit_body(refs=()))
            await page.emit_request(req)
            await page.emit_response(
                _FakeResp(
                    "jIps6",
                    _reply("jIps6", [_wire_record(1, status=3), _wire_record(2, status=3)]),
                    req=req,
                )
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click)
    with pytest.raises(RuntimeError, match="first callback failed"):
        await _observe_many(
            comp,
            page,
            expected_count=2,
            poll_timeout_s=1.0,
            on_started=on_started,
            project_id=_PID,
            submit_rpcs=("jIps6",),
        )
    assert sibling_finished.is_set()


@pytest.mark.asyncio
async def test_failed_future_started_callback_surfaces_from_multi_submit() -> None:
    page = _SubmitPage()
    comp = MagicMock()
    comp._await_submit_enabled = AsyncMock()
    comp._read_listing = AsyncMock(return_value=None)

    def on_started(_started: VideoStarted) -> asyncio.Future[None]:
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        future.set_exception(RuntimeError("future callback failed"))
        return future

    async def click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", _edit_body(refs=()))
            await page.emit_request(req)
            await page.emit_response(
                _FakeResp("jIps6", _reply("jIps6", [_wire_record(1, status=3)]), req=req)
            )

        asyncio.create_task(drive())

    comp._click = AsyncMock(side_effect=click)
    with pytest.raises(RuntimeError, match="future callback failed"):
        await _observe_many(
            comp,
            page,
            expected_count=1,
            poll_timeout_s=1.0,
            on_started=on_started,
            project_id=_PID,
            submit_rpcs=("jIps6",),
        )


def test_record_failed_operation_promotes_only_completed_download_media_ids(
    tmp_path: Path,
) -> None:
    from gflow_cli.data.models import OperationKind
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.errors import MediaDownloadError

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    m1 = "1" * 8 + "-2222-2222-2222-222222222222"
    m2 = "2" * 8 + "-2222-2222-2222-222222222222"
    req = EditVideoRequest(prompt="glow", source_video=clip, count=2)

    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        for mid in (m1, m2):
            recorder.record_started_video(
                profile_name="p1",
                profile_dir=tmp_path / "profile_p1",
                request=req,
                started=VideoStarted(media_id=mid, project_id=_PID, workflow_id=_WF),
            )

        # Total download failure promotes every confirmed completed variant to SUCCESSFUL.
        dl_exc = MediaDownloadError("cdn failed", media_id=m1)
        dl_exc.completed_media_ids = [m1, m2]  # type: ignore[attr-defined]
        recorder.record_failed_operation(
            profile_name="p1",
            profile_dir=tmp_path / "profile_p1",
            command="video edit",
            mode=OperationKind.EDIT,
            exc=dl_exc,
            request=req,
            flow_project_id=_PID,
            flow_media_ids=[m1, m2],
        )
        asset_rows = store.conn.execute(
            "SELECT flow_media_id, status FROM assets WHERE flow_media_id IN (?, ?) "
            "ORDER BY flow_media_id",
            (m1, m2),
        ).fetchall()
        assert [tuple(r) for r in asset_rows] == [
            (m1, "MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            (m2, "MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        ]
        op_rows = store.conn.execute(
            "SELECT o.status FROM operations o WHERE o.mode = 'edit' ORDER BY o.id"
        ).fetchall()
        assert [r[0] for r in op_rows] == ["failed", "failed"]


def test_record_failed_operation_non_download_error_does_not_promote_assets(
    tmp_path: Path,
) -> None:
    from gflow_cli.data.models import OperationKind
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    m3 = "3" * 8 + "-2222-2222-2222-222222222222"
    req = EditVideoRequest(prompt="glow", source_video=clip, count=2)

    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_started_video(
            profile_name="p1",
            profile_dir=tmp_path / "profile_p1",
            request=req,
            started=VideoStarted(media_id=m3, project_id=_PID, workflow_id=_WF),
        )
        # Non-download exception carrying completed_media_ids must NOT promote pending assets.
        timeout_exc = TransportTimeoutError(detail="timed out", route="migrated.status")
        timeout_exc.completed_media_ids = [m3]  # type: ignore[attr-defined]
        recorder.record_failed_operation(
            profile_name="p1",
            profile_dir=tmp_path / "profile_p1",
            command="video edit",
            mode=OperationKind.EDIT,
            exc=timeout_exc,
            request=req,
            flow_project_id=_PID,
            flow_media_ids=[m3],
        )
        m3_asset = repo.get_asset_by_flow_media_id("p1", m3)
        assert m3_asset is not None and m3_asset.status == "pending"


async def _observe_two(
    page: _SubmitPage, replies: list[str], *, on_started: Any = None
) -> list[GenerationRecord]:
    """One two-clip POST answered by ``replies`` in order."""
    composer_mock = MagicMock()
    composer_mock._await_submit_enabled = AsyncMock()
    composer_mock._read_listing = AsyncMock(return_value=None)
    body = _freq("jIps6", [[[[None, _WF], None, "macaron_cookie_edit", 2]]])

    async def fake_click(*_a: Any, **_kw: Any) -> None:
        async def drive() -> None:
            req = _FakeReq("jIps6", body)
            await page.emit_request(req)
            for reply in replies:
                await page.emit_response(_FakeResp("jIps6", reply, req=req))

        asyncio.create_task(drive())

    composer_mock._click = AsyncMock(side_effect=fake_click)
    return await _observe_many(
        composer_mock,
        page,  # type: ignore[arg-type]
        expected_count=2,
        poll_timeout_s=0.2,
        on_started=on_started,
        project_id=_PID,
        submit_rpcs=("jIps6",),
    )


@pytest.mark.asyncio
async def test_a_refusal_in_a_later_reply_does_not_drop_its_status_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        multi_mod,
        "_submit_refusal",
        lambda text, _rpcids: ContentPolicyError(detail="no") if "REFUSED" in text else None,
    )
    submit = _reply("jIps6", [_wire_record(1, status=6), _wire_record(2, status=6)])
    done = _reply(
        "jwpduf",
        [_wire_record(i, status=3, url=f"https://x/REFUSED-{i}.mp4") for i in (1, 2)],
    )
    recs = await _observe_two(_SubmitPage(), [submit, done])
    assert [r.status for r in recs] == [3, 3]


@pytest.mark.asyncio
async def test_a_failing_started_callback_still_reports_every_clip_and_is_raised() -> None:
    seen: list[str] = []

    def on_started(started: Any) -> None:
        seen.append(started.media_id)
        raise RuntimeError("recorder down")

    submit = _reply("jIps6", [_wire_record(i, status=3, url=f"https://x/{i}.mp4") for i in (1, 2)])
    with pytest.raises(RuntimeError, match="recorder down"):
        await _observe_two(_SubmitPage(), [submit], on_started=on_started)
    assert len(seen) == 2


# --- the post-attach settings pass: Flow renders no model picker once a clip is attached ---


def _picker_missing() -> UiSelectorDriftError:
    return UiSelectorDriftError(
        detail=(
            "migrated host: the model picker (arrow_drop_down) is missing in the settings "
            "pane, so the model cannot be checked or chosen (host=migrated)"
        )
    )


def _settings_pane(*, picker_buttons: int) -> MagicMock:
    """A pane whose model-picker button locator matches *picker_buttons* elements."""
    pane = MagicMock()
    pane.locator.return_value.filter.return_value.first.count = AsyncMock(
        return_value=picker_buttons
    )
    return pane


def _settings_composer(pane: MagicMock, select_model_error: Exception | None) -> MagicMock:
    fake = MagicMock()
    fake._open_pane = AsyncMock(return_value=pane)
    fake._select = AsyncMock()
    fake._select_model = AsyncMock(side_effect=select_model_error)
    fake._close_pane = AsyncMock()
    return fake


def _local_request(files: dict[str, Path]) -> EditVideoRequest:
    return EditVideoRequest(
        prompt="g",
        source_video=files["clip"],
        aspect=Aspect.LANDSCAPE,
        resolution="720p",
        max_credits=12,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 3])
async def test_the_post_attach_pass_goes_on_when_the_pane_has_no_model_picker(
    count: int,
    files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: Any,
) -> None:
    monkeypatch.setattr(edit_mod, "_select_resolution", AsyncMock())
    monkeypatch.setattr(edit_mod, "_stable_quote", AsyncMock(return_value=9))
    pane = _settings_pane(picker_buttons=0)
    fake = _settings_composer(pane, _picker_missing())
    page = MagicMock()
    quoted = await edit_mod._apply_main_edit_settings(
        fake, page, replace(_local_request(files), count=count), quote=True, after_attach=True
    )
    assert quoted == 9
    # The rest of the pass still runs: aspect, resolution and count are applied and read back.
    axes = [c.kwargs["axis"] for c in fake._select.await_args_list]
    assert axes == ["mode", "submode", "aspect", "count"]
    assert f"x{count}" in str(fake._select.await_args_list[-1])
    edit_mod._select_resolution.assert_awaited_once()  # type: ignore[attr-defined]
    fake._close_pane.assert_awaited_once_with(page, strict=True)
    # Not silent: the skipped re-check is logged with the model that was bound earlier.
    [warning] = [
        e
        for e in install_log_capture.entries
        if e["event"] == "migrated_video_edit.model_picker_absent_after_attach"
    ]
    assert warning["model"] == VideoModel.OMNI_1_2_FLASH.value
    assert warning["log_level"] == "warning"


@pytest.mark.asyncio
async def test_the_pre_attach_pass_still_refuses_a_missing_model_picker(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_select_resolution", AsyncMock())
    fake = _settings_composer(_settings_pane(picker_buttons=0), _picker_missing())
    page = MagicMock()
    with pytest.raises(UiSelectorDriftError, match="model picker"):
        await edit_mod._apply_main_edit_settings(fake, page, _local_request(files), quote=False)
    fake._close_pane.assert_awaited_once_with(page, strict=False)
    assert [c.kwargs["axis"] for c in fake._select.await_args_list] == ["mode", "submode"]


@pytest.mark.asyncio
async def test_a_present_picker_that_fails_is_not_tolerated_after_attach(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only an ABSENT picker is let through; one that is there but misbehaves still stops it."""
    monkeypatch.setattr(edit_mod, "_select_resolution", AsyncMock())
    drift = UiSelectorDriftError(detail="migrated host: model menu did not open (host=migrated)")
    fake = _settings_composer(_settings_pane(picker_buttons=1), drift)
    with pytest.raises(UiSelectorDriftError, match="did not open"):
        await edit_mod._apply_main_edit_settings(
            fake, MagicMock(), _local_request(files), quote=True, after_attach=True
        )
    fake._close_pane.assert_awaited_once()
    assert fake._close_pane.await_args.kwargs == {"strict": False}


@pytest.mark.asyncio
async def test_a_model_refusal_that_is_not_drift_is_never_swallowed_after_attach(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(edit_mod, "_select_resolution", AsyncMock())
    refusal = ConfigurationError(detail="model 'x' is not offered on this account")
    fake = _settings_composer(_settings_pane(picker_buttons=0), refusal)
    with pytest.raises(ConfigurationError, match="not offered"):
        await edit_mod._apply_main_edit_settings(
            fake, MagicMock(), _local_request(files), quote=True, after_attach=True
        )


@pytest.mark.asyncio
async def test_an_agreeing_picker_after_attach_is_still_checked(
    files: dict[str, Path], monkeypatch: pytest.MonkeyPatch, install_log_capture: Any
) -> None:
    """On an account where Flow still renders the picker after attaching, the re-check runs."""
    monkeypatch.setattr(edit_mod, "_select_resolution", AsyncMock())
    monkeypatch.setattr(edit_mod, "_stable_quote", AsyncMock(return_value=9))
    pane = _settings_pane(picker_buttons=1)
    fake = _settings_composer(pane, None)
    await edit_mod._apply_main_edit_settings(
        fake, MagicMock(), _local_request(files), quote=True, after_attach=True
    )
    fake._select_model.assert_awaited_once()
    # A pass that succeeds neither probes for an absent picker nor logs the carve-out.
    pane.locator.return_value.filter.return_value.first.count.assert_not_awaited()
    assert not [
        e
        for e in install_log_capture.entries
        if e["event"] == "migrated_video_edit.model_picker_absent_after_attach"
    ]


@pytest.mark.asyncio
async def test_local_edit_asks_for_the_post_attach_pass_only_after_attaching(
    files: dict[str, Path], composer: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[tuple[str, bool]] = []

    async def settings(*_a: Any, **kw: Any) -> int:
        order.append(("settings", kw.get("after_attach", False)))
        return 9

    async def attach(*_a: Any, **kw: Any) -> None:
        order.append((kw["what"], False))

    monkeypatch.setattr(edit_mod, "_apply_main_edit_settings", settings)
    monkeypatch.setattr(edit_mod, "_attach_by_click", attach)
    await _run(
        EditVideoRequest(
            prompt="g", source_video=files["clip"], reference_images=(files["ref"],), max_credits=12
        )
    )
    # The tolerant pass is the one after the clip and the reference are attached, never before.
    assert order == [
        ("settings", False),
        ("source video", False),
        ("reference image", False),
        ("settings", True),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(("buttons", "absent"), [(0, True), (1, False)])
async def test_the_model_picker_is_absent_only_when_no_button_matches(
    buttons: int, absent: bool
) -> None:
    from gflow_cli.api.transports import _mc_common

    pane = _settings_pane(picker_buttons=buttons)
    assert await _mc_common._model_picker_absent(MagicMock(), pane) is absent  # noqa: SLF001
    # Same selector as the visible-picker check: never the image aspect dropdown trigger.
    assert pane.locator.call_args.args[0] == "button:not(.aspect-ratio-menu-trigger)"
