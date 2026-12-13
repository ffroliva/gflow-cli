"""The video-to-video edit transport: preparation, credit safety and the submit."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.transports import migrated_video_edit as edit_mod
from gflow_cli.api.transports._mc_upload_video import UploadedVideo
from gflow_cli.api.transports.batchexecute import GenerationRecord
from gflow_cli.api.transports.migrated_extend import SourceClip
from gflow_cli.api.video import Aspect, EditVideoRequest, VideoModel, VideoStarted
from gflow_cli.errors import (
    ConfigurationError,
    CreditCapExceededError,
    FlowHostMigratedError,
    ReferenceNotFoundError,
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
async def test_the_post_attach_pass_goes_on_when_the_pane_has_no_model_picker(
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
        fake, page, _local_request(files), quote=True, after_attach=True
    )
    assert quoted == 9
    # The rest of the pass still runs: aspect, resolution and count are applied and read back.
    axes = [c.kwargs["axis"] for c in fake._select.await_args_list]
    assert axes == ["mode", "submode", "aspect", "count"]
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
