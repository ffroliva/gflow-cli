"""#799's agent-only composer driver, against a real CSS engine.

The fixture is a scripted stand-in for the surface measured on 2026-09-15
(`docs/superpowers/spikes/2026-09-15-agent-only-composer-drive-surface.md`): ProseMirror
editor, generate/stop icon buttons, `flow-permission-message` credit gates with
`div[role=radio].option-row` rows that turn `.read-only` once answered, grid tiles whose
media are signed `flow-content.google/{image,video}/<uuid>` URLs, and the Agent settings
pane (aria-checked radios in `mat-button-toggle-group`s, `[role=menuitem]` model menus,
`settings-save-button`). Its markup follows the captures; its timing is invented and short.

No account, no network, no credits; skips when Chromium is absent.
"""

# ruff: noqa: E501 - the fixture is inline HTML/JS; wrapping it would hide its shape

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api import image as image_api
from gflow_cli.api import video as video_api
from gflow_cli.api.transports import agent_only_composer as aoc
from gflow_cli.api.transports.migrated_composer import (
    IMAGE_MODEL_MENU_MATCHERS,
    VIDEO_MODEL_MENU_MATCHERS,
)
from gflow_cli.errors import (
    FlowAgentUiError,
    FlowHostMigratedError,
    TransportTimeoutError,
    UiSelectorDriftError,
    is_retryable,
)

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Page

FIXTURE = r"""
<div id="grid"></div>
<div id="chat"></div>
<flow-creative-agent-prompt-box>
  <flow-rich-text-editor><div class="ProseMirror" contenteditable="true"></div></flow-rich-text-editor>
  <span id="slot"></span>
  <button class="agent-action-button" id="tune"><mat-icon>tune</mat-icon></button>
</flow-creative-agent-prompt-box>
<div id="panel"></div>
<script>
const S = Object.assign({kind: 'image', gates: 0, produce: 1, delay: 120, idle: false,
  staleGate: false, preMedia: false, dupe: false, posterOnly: false}, window.SCENARIO || {});
window.log = {submitted: null, approvals: 0, rejections: 0, approvedTitles: [], saves: []};
const state = {groups: [0, 1, 0, 0],
  models: {image: '\u{1F34C} Nano Banana 2', video: 'Omni 1.1 Flash'}, confirm: 0};
const LIGS = [['crop_16_9', 'crop_landscape', 'crop_square', 'crop_portrait', 'crop_9_16'],
  null, ['crop_16_9', 'crop_9_16'], null];
const MENUS = {image: ['\u{1F34C} Nano Banana 2', '\u{1F34C} Nano Banana Pro', 'Nano Banana 2 Lite'],
  video: ['Omni 1.1 Flash', 'Veo 3.1 - Lite', 'Veo 3.1 - Fast', 'Veo 3.1 - Quality']};
const uid = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;
const cdn = (k, n) => `https://flow-content.google/${k}/${uid(n)}?Expires=1&Signature=secret`;
let seq = 100;
function setSubmit(inFlight) {
  const slot = document.getElementById('slot');
  slot.innerHTML = inFlight
    ? '<flow-stop-icon-button><button class="stop-button"><mat-icon>stop</mat-icon></button></flow-stop-icon-button>'
    : '<flow-generate-icon-button><button class="generate-icon-button"><mat-icon>arrow_forward</mat-icon></button></flow-generate-icon-button>';
  if (!inFlight) slot.querySelector('button').onclick = submit;
}
function tile(kind, n) {
  const t = document.createElement(kind === 'image' ? 'flow-image-tile' : 'flow-video-tile');
  // Measured 2026-10-04: image tiles load an opaque `/asb/` 512-px preview and carry the
  // media id on `<img data-media-id>` instead of in the src.
  t.innerHTML = S.asbImages
    ? `<img src="https://flow.google.com/asb/opaque-${n}=s512-rw" data-media-id="${uid(n)}">`
    : `<img src="${cdn('image', n)}">`;
  document.getElementById('grid').prepend(t);  // newest first, as measured
  if (S.dupe) {
    const o = document.createElement('flow-a2ui-image-option');
    o.innerHTML = `<img src="${cdn('image', n)}">`;
    document.getElementById('chat').appendChild(o);
  }
  return t;
}
// Measured 2026-09-15: a video tile is a `flow-pending-tile` (queued, then a percentage)
// until it is REPLACED by the finished tile. On a fresh session the finished tile carries
// `<video src=flow-content.google/video/<uuid>>`; on a re-rendered grid it carries opaque
// `/asb/` media and mounts `<video>` only on hover. The chat option's poster names the uuid,
// and may appear before the clip is ready.
function videoTile(n) {
  const t = document.createElement('flow-video-tile');
  t.innerHTML = '<flow-pending-tile class="queued"><div class="header-leading queued">Queued</div></flow-pending-tile>';
  const opt = document.createElement('flow-a2ui-video-option');
  opt.innerHTML = S.optionEarly ? `<img src="${cdn('image', n)}">` : '<img>';
  document.getElementById('chat').appendChild(opt);
  // optionFirst: the chat names the clip before its pending tile mounts, so for a moment
  // nothing is pending and the newest finished tile is still the OLD one.
  if (S.optionFirst) { setTimeout(() => document.getElementById('grid').prepend(t), S.delay); }
  else document.getElementById('grid').prepend(t);
  setTimeout(() => { t.innerHTML = '<flow-pending-tile><div class="loading-percentage">40%</div></flow-pending-tile>'; }, S.delay);
  if (S.posterOnly) return;
  setTimeout(() => {
    // #1354 (reported 2026-11-19): the chat option's poster is opaque `/asb/` too.
    opt.querySelector('img').src = S.optionAsb ? `https://flow.google.com/asb/opaque-opt-${n}` : cdn('image', n);
    if (S.readyMedia === 'asb') {
      const asb = `https://flow.google.com/asb/opaque-${n}`;
      t.innerHTML = `<img class="thumbnail" src="${asb}">`;
      t.onmouseenter = () => { if (!S.noHoverVideo && !t.querySelector('video')) t.insertAdjacentHTML('beforeend', `<video src="${asb}"></video>`); };
    } else {
      t.innerHTML = `<video src="${cdn('video', n)}"></video>`;
    }
  }, S.delay * 2);
}
// Measured title (#988, en): count first, credits last. `titleLag` renders it late.
function gateTitle(quoted) {
  return S.gateTitle !== undefined ? S.gateTitle
    : `Would you like me to kick off this ${quoted || S.quoted || 1} video generation, costing 10 credits?`;
}
function gate(quoted) {
  const m = document.createElement('flow-permission-message');
  m.innerHTML = '<p class="title"></p><div role="radiogroup">' + ['check', 'check', 'close'].map(l =>
    `<div role="radio" class="option-row"><mat-icon>${l}</mat-icon></div>`).join('') + '</div>';
  const title = m.querySelector('p.title');
  if (S.titleLag) setTimeout(() => { title.textContent = gateTitle(quoted); }, S.titleLag);
  else title.textContent = gateTitle(quoted);
  const rows = m.querySelectorAll('.option-row');
  const answer = () => rows.forEach(r => r.classList.add('read-only'));
  rows[0].onclick = () => {
    window.log.approvedTitles.push(title.textContent);
    answer();
    window.log.approvals++;
    if (window.log.approvals < S.gates) setTimeout(gate, 0); else produce();
  };
  rows[2].onclick = () => { answer(); window.log.rejections++; };
  document.getElementById('chat').appendChild(m);
}
function produce() {
  setSubmit(true);
  setTimeout(() => {
    for (let i = 0; i < S.produce; i++) {
      const n = seq++;
      if (S.kind === 'video') videoTile(n); else tile('image', n);
    }
    setTimeout(() => setSubmit(false), S.delay * 2);
  }, S.delay);
}
function submit() {
  window.log.submitted = document.querySelector('.ProseMirror').innerText;
  // Measured: a re-render swaps an existing tile's cdn media for opaque /asb/ — same clip.
  if (S.rerenderOld) setTimeout(() => {
    const old = document.getElementById('old-video');
    old.innerHTML = '<img class="thumbnail" src="https://flow.google.com/asb/opaque-old">';
  }, S.delay);
  setSubmit(true);
  setTimeout(() => {
    if (S.idle) {
      setSubmit(false);
      if (S.reply) document.getElementById('chat').insertAdjacentHTML('beforeend', `<flow-chat-bubble>${S.reply}</flow-chat-bubble>`);
      return;
    }
    if (S.gates > 0) { setSubmit(false); gate(); if (S.extraGate) gate(S.extraGate); return; }
    produce();
  }, S.delay);
}
function renderPane() {
  const p = document.getElementById('panel');
  const draft = JSON.parse(JSON.stringify(state));
  const groups = LIGS.map((ligs, gi) => '<mat-button-toggle-group>' +
    (ligs || ['x1', 'x2', 'x3', 'x4']).map((l, i) =>
      `<button role="radio" data-g="${gi}" aria-checked="${state.groups[gi] === i}">` +
      `${ligs ? `<mat-icon>${l}</mat-icon>` : l}</button>`).join('') + '</mat-button-toggle-group>');
  p.innerHTML = `<flow-agent-panel><button class="header-action" id="pane-back"><mat-icon>arrow_back</mat-icon></button><flow-settings-view>
    <mat-radio-group>${[0, 1].map(i => `<mat-radio-button><input type="radio" name="c" data-c="${i}" value="${i + 1}"
      ${state.confirm === i ? 'checked' : ''}></mat-radio-button>`).join('')}</mat-radio-group>
    ${groups[0]}${groups[1]}
    <button class="image-model-picker-button">${state.models.image}<mat-icon>arrow_drop_down</mat-icon></button>
    ${groups[2]}${groups[3]}
    <button class="video-model-picker-button">${state.models.video}<mat-icon>arrow_drop_down</mat-icon></button>
    <button class="settings-save-button">Save</button></flow-settings-view></flow-agent-panel>`;
  p.querySelectorAll('button[role=radio]').forEach(b => b.onclick = () => {
    const g = +b.dataset.g;
    const all = [...p.querySelectorAll(`button[data-g="${g}"]`)];
    draft.groups[g] = all.indexOf(b);
    // Like Angular: the attribute lands after the click handler returns, not during it.
    setTimeout(() => all.forEach(x => x.setAttribute('aria-checked', String(x === b))), S.radioLagMs || 0);
  });
  p.querySelectorAll('input[data-c]').forEach(r => r.onchange = () => { draft.confirm = +r.dataset.c; });
  for (const k of ['image', 'video']) {
    const pick = p.querySelector(`.${k}-model-picker-button`);
    pick.onclick = () => {
      if (S.noMenu) return;
      const menu = document.createElement('div');
      menu.className = 'cdk-overlay-pane';
      menu.innerHTML = MENUS[k].map(t => `<button role="menuitem">${t}</button>`).join('');
      menu.querySelectorAll('[role=menuitem]').forEach(it => it.onclick = () => {
        if (S.deadMenu) { menu.remove(); return; }
        draft.models[k] = it.textContent; pick.firstChild.textContent = it.textContent; menu.remove();
      });
      document.body.appendChild(menu);
    };
  }
  p.querySelector('#pane-back').onclick = () => { p.innerHTML = ''; };  // discards the draft
  p.querySelector('.settings-save-button').onclick = () => {
    Object.assign(state, draft);
    window.log.saves.push(JSON.parse(JSON.stringify(state)));
    p.innerHTML = '';
  };
}
document.getElementById('tune').onclick = renderPane;
setSubmit(false);
if (S.preMedia) tile('image', 1);
if (S.rerenderOld || S.oldVideo) {
  const old = document.createElement('flow-video-tile');
  old.id = 'old-video';
  old.innerHTML = `<video src="${cdn('video', 1)}"></video>`;
  document.getElementById('grid').prepend(old);
}
if (S.staleGate) gate();
if (S.prePending) {
  const busy = document.createElement('flow-video-tile');
  busy.innerHTML = '<flow-pending-tile><div class="loading-percentage">70%</div></flow-pending-tile>';
  document.getElementById('grid').prepend(busy);
}
</script>
"""


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aoc, "POLL_S", 0.05)
    monkeypatch.setattr(aoc, "CHAT_POLL_S", 0.05)
    monkeypatch.setattr(aoc, "IDLE_S", 0.8)
    monkeypatch.setattr(aoc, "GATE_SETTLE_S", 2.0)
    monkeypatch.setattr(aoc, "LISTING_RETRY_S", 1.2)


async def _load(page: Page, **scenario: Any) -> None:
    await page.set_content(f"<script>window.SCENARIO={json.dumps(scenario)}</script>{FIXTURE}")


async def _log(page: Page) -> dict[str, Any]:
    return await page.evaluate("window.log")


# --- directives -------------------------------------------------------------------------


def test_image_directive() -> None:
    assert (
        aoc.compose_image_directive("a boat", 1, "9:16")
        == "Make me a picture of a boat in a 9:16 aspect ratio."
    )
    assert aoc.compose_image_directive("a boat", 3, "1:1").startswith("Make me 3 pictures of")


def test_video_directive() -> None:
    assert (
        aoc.compose_video_directive("a boat", 4, "9:16")
        == "Make me a 4 second video of a boat in a 9:16 aspect ratio."
    )
    assert (
        aoc.compose_video_directive("a boat", None, "16:9")
        == "Make me a video of a boat in a 16:9 aspect ratio."
    )


# --- generation: gates, baseline, completion ---------------------------------------------


@pytest.mark.asyncio
async def test_a_stale_gate_is_never_approved_and_our_own_gate_is(page: Page) -> None:
    await _load(page, kind="video", gates=1, staleGate=True)
    media = await aoc.AgentOnlyComposer().generate(
        page, "Make me a video", kind="video", count=1, budget_s=10
    )
    assert len(media) == 1 and "/video/" in media[0].src
    log = await _log(page)
    assert log["approvals"] == 1
    assert log["submitted"] == "Make me a video"
    stale_rows = page.locator("flow-permission-message").first.locator(".option-row.read-only")
    assert await stale_rows.count() == 0, "the pre-existing gate was clicked"


@pytest.mark.asyncio
async def test_a_gate_quoting_more_clips_than_requested_is_rejected_not_approved(
    page: Page,
) -> None:
    """#988: one gate can bill several clips. Read its count before answering it."""
    await _load(page, kind="video", gates=1, quoted=2)
    with pytest.raises(FlowAgentUiError, match="rejected") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    log = await _log(page)
    assert (log["approvals"], log["rejections"]) == (0, 1)
    assert is_retryable(exc.value) is False
    assert exc.value.remediation_hint == aoc._REJECTED_HINT  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_gate_title_that_renders_late_is_read_once_complete(page: Page) -> None:
    """The rows can be live before the title text is in: never approve on a half title."""
    await _load(page, kind="video", gates=1, titleLag=300)
    (media,) = await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert "/video/" in media.src
    log = await _log(page)
    assert log["approvals"] == 1
    assert "1 video generation" in log["approvedTitles"][0], "approved before the title rendered"


@pytest.mark.asyncio
async def test_two_gates_at_once_never_approve_the_one_that_was_not_read(page: Page) -> None:
    """Review of #988: the gate whose count was read is the gate that is approved."""
    await _load(page, kind="video", gates=1, extraGate=2)
    with pytest.raises(FlowAgentUiError, match="second") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert (await _log(page))["approvals"] == 0
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_the_measured_russian_gate_is_approved_for_one_clip(page: Page) -> None:
    await _load(page, kind="video", gates=1, gateTitle="Сгенерировать 1 видео за бонусы (10)?")
    await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert (await _log(page))["approvals"] == 1


@pytest.mark.asyncio
async def test_a_video_gate_whose_count_cannot_be_read_is_never_approved(page: Page) -> None:
    """An unmeasured title shape fails closed: nothing is clicked, so nothing is billed."""
    await _load(page, kind="video", gates=1, gateTitle="Shall I go ahead?")
    with pytest.raises(FlowAgentUiError, match="could not read") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    log = await _log(page)
    assert (log["approvals"], log["rejections"]) == (0, 0)
    assert is_retryable(exc.value) is False


@pytest.mark.asyncio
async def test_an_image_gate_whose_count_cannot_be_read_is_still_approved(page: Page) -> None:
    """Image gates are unmeasured and cost no credits; the extra-tile check still guards."""
    await _load(page, kind="image", gates=1, gateTitle="Shall I go ahead?")
    media = await aoc.AgentOnlyComposer().generate(page, "x", kind="image", count=1, budget_s=10)
    assert len(media) == 1
    assert (await _log(page))["approvals"] == 1


@pytest.mark.asyncio
async def test_a_second_gate_stops_the_run_after_one_approval(page: Page) -> None:
    await _load(page, kind="video", gates=2)
    with pytest.raises(FlowAgentUiError, match="second") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert (await _log(page))["approvals"] == 1
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_a_pending_tile_is_not_a_finished_video_even_with_a_chat_poster(page: Page) -> None:
    await _load(page, kind="video", posterOnly=True, optionEarly=True)
    with pytest.raises(TransportTimeoutError) as exc_info:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=1.5)
    # The request was submitted: a blind retry would bill a second clip.
    assert is_retryable(exc_info.value) is False


@pytest.mark.asyncio
async def test_a_re_rendered_old_tile_is_not_ready_while_the_new_clip_is_pending(
    page: Page,
) -> None:
    """Head changed (cdn -> /asb/) and the chat already names the new clip, but a
    `flow-pending-tile` is still there: not ready."""
    await _load(page, kind="video", rerenderOld=True, posterOnly=True, optionEarly=True)
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=1.5)


@pytest.mark.asyncio
async def test_a_re_rendered_old_tile_is_not_a_new_clip(page: Page) -> None:
    """Head changed and nothing is pending, but no new uuid exists: nothing was made."""
    await _load(page, kind="video", rerenderOld=True, idle=True)
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=1.5)


@pytest.mark.asyncio
async def test_a_finished_video_with_a_session_cdn_src(page: Page) -> None:
    await _load(page, kind="video")
    (media,) = await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert media.uuid == "00000000-0000-4000-8000-000000000100"
    assert media.src.startswith("https://flow-content.google/video/")


@pytest.mark.asyncio
async def test_a_finished_video_with_opaque_media_is_named_by_the_chat_poster(page: Page) -> None:
    """Live 2026-09-15: a run timed out on a clip that existed — its tile had no uuid."""
    await _load(page, kind="video", readyMedia="asb")
    (media,) = await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert media.uuid == "00000000-0000-4000-8000-000000000100"
    assert media.src == "https://flow.google.com/asb/opaque-100"


@pytest.mark.asyncio
async def test_duplicates_and_pre_existing_media_are_not_results(page: Page) -> None:
    await _load(page, kind="image", produce=2, dupe=True, preMedia=True)
    media = await aoc.AgentOnlyComposer().generate(page, "x", kind="image", count=2, budget_s=10)
    uuids = [m.uuid for m in media]
    assert len(uuids) == 2 == len(set(uuids))
    assert "00000000-0000-4000-8000-000000000001" not in uuids


@pytest.mark.asyncio
async def test_an_opaque_asb_image_is_named_by_its_data_media_id_and_fetched_full_size(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The src names no uuid: the id comes from `data-media-id`, the pre-existing tile is in
    the baseline by that same id, and the download URL asks for the original size."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="image", asbImages=True, preMedia=True)
    (image,) = await aoc.run_agent_images(
        page, image_api.GenerateImageRequest(prompt="x"), project_id="p1"
    )
    assert image.media_name == "00000000-0000-4000-8000-000000000100"
    assert image.fife_url == "https://flow.google.com/asb/opaque-100=s0"


@pytest.mark.asyncio
async def test_an_image_does_not_report_the_requested_model_as_the_rendered_one(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1012: asked for nano-pro, Flow rendered Nano Banana 2.1, gflow reported GEM_PIX_2.
    Nothing on this composer observes the rendered model, so none is reported (as #789)."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="image", asbImages=True)
    (image,) = await aoc.run_agent_images(
        page,
        image_api.GenerateImageRequest(prompt="x", model=image_api.Model.GEM_PIX_2),
        project_id="p1",
    )
    assert image.model_name_type is None


@pytest.mark.asyncio
async def test_an_image_reports_the_size_of_the_file_it_downloads_not_of_the_grid_preview(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reported live on #824: the table printed 382x512 for an 896x1200 file, because the
    size was read off the 512-px grid preview while the download asks `/asb/` for `=s0`."""
    import io

    from PIL import Image

    from gflow_cli.config import reset_settings

    def png(w: int, h: int) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (w, h)).save(buf, format="PNG")
        return buf.getvalue()

    sizes = {"=s512-rw": png(382, 512), "=s0": png(896, 1200)}

    async def serve(route: Any) -> None:
        body = next((b for spec, b in sizes.items() if route.request.url.endswith(spec)), None)
        if body is None:
            await route.abort()
        else:
            await route.fulfill(body=body, content_type="image/png")

    await page.route("https://flow.google.com/asb/**", serve)
    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="image", asbImages=True)
    (image,) = await aoc.run_agent_images(
        page, image_api.GenerateImageRequest(prompt="x"), project_id="p1"
    )
    assert image.dimensions == (896, 1200)


@pytest.mark.asyncio
async def test_more_images_than_requested_is_a_typed_failure(page: Page) -> None:
    await _load(page, kind="image", produce=3)
    with pytest.raises(FlowAgentUiError, match="3") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="image", count=1, budget_s=10)
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_a_turn_that_makes_nothing_fails_fast(page: Page) -> None:
    await _load(page, kind="image", idle=True)
    with pytest.raises(FlowAgentUiError, match="no image") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="image", count=1, budget_s=30)
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_signed_urls_in_the_agent_reply_never_reach_the_error_text(page: Page) -> None:
    """The last reply is quoted into the error; a signed URL in it must be redacted."""
    reply = "I could not. See https://flow-content.google/image/x?Expires=1&Signature=secret"
    await _load(page, kind="image", idle=True, reply=reply)
    with pytest.raises(FlowAgentUiError, match="I could not") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="image", count=1, budget_s=30)
    assert "Signature=secret" not in str(exc.value)


def _assert_not_retried(exc: FlowAgentUiError) -> None:
    """After a submit a retry can bill again: never retryable, and never the default advice
    to switch Chrome profile and re-run."""
    assert is_retryable(exc) is False
    assert exc.remediation_hint == aoc._AFTER_SUBMIT_HINT  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_two_clips_queued_for_one_is_a_typed_failure(page: Page) -> None:
    """Review: one gate can cover several clips, so one approval did not bound the spend."""
    await _load(page, kind="video", gates=1, produce=2)
    with pytest.raises(FlowAgentUiError, match="2 videos were queued") as exc:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_a_clip_already_pending_refuses_before_submitting(page: Page) -> None:
    """Review: after a timed-out run the old clip could finish during ours and be returned."""
    await _load(page, kind="video", prePending=True)
    with pytest.raises(FlowAgentUiError, match="still generating") as info:
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert (await _log(page))["submitted"] is None
    assert info.value.charged == "no"  # #1320


@pytest.mark.asyncio
async def test_the_old_newest_tile_is_not_returned_while_the_new_clip_has_not_mounted(
    page: Page,
) -> None:
    """The chat names the new clip before its pending tile exists: for that moment nothing is
    pending and the head is the pre-submit tile. Only the head-changed guard waits it out."""
    await _load(page, kind="video", oldVideo=True, optionEarly=True, optionFirst=True, delay=400)
    (media,) = await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=10)
    assert media.uuid == "00000000-0000-4000-8000-000000000100"


@pytest.mark.asyncio
async def test_a_finished_tile_whose_video_never_mounts_keeps_polling(page: Page) -> None:
    """A poster-only tile with nothing pending is not ready; the hover probe must not abort."""
    await _load(page, kind="video", readyMedia="asb", noHoverVideo=True)
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=2)


# --- #1354: every clip URL is opaque /asb/, so the project listing names the clip ------------

NEW_CLIP = "aaaaaaaa-0000-4000-8000-000000000100"
OLD_CLIP = "bbbbbbbb-0000-4000-8000-000000000001"


def _listed(token: str, media: str, *, created: float, status: int = 3) -> list[Any]:
    """A `Zzl0ze` generation record, reduced to the slots the lookup reads."""
    details: list[Any] = [None] * 11
    details[0] = [int(created)]
    details[8] = [status]
    details[10] = f"https://lh3.googleusercontent.com/asb/{token}=s512"
    return [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        media,
        None,
        None,
        details,
    ]


def _listing(*records: list[Any], answers: bool = True) -> Any:
    calls: list[float] = []

    async def read(budget_s: float) -> Any:
        assert 1.0 <= budget_s <= aoc.LISTING_READ_BUDGET_S
        calls.append(time.monotonic())
        return [None, [list(records)]] if answers else None

    read.calls = calls  # type: ignore[attr-defined]
    return read


@pytest.mark.asyncio
async def test_an_all_asb_clip_is_named_by_its_listing_record_1354(page: Page) -> None:
    """Reported 2026-11-19: tile, hover player and chat option all `/asb/`, no media id
    anywhere; the run timed out on a clip Flow had billed and finished."""
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    read = _listing(
        _listed("opaque-old", OLD_CLIP, created=time.time() - 3600),
        _listed("opaque-100", NEW_CLIP, created=time.time()),
    )
    from structlog.testing import capture_logs

    seen: list[str] = []
    with capture_logs() as logs:
        (media,) = await aoc.AgentOnlyComposer().generate(
            page,
            "x",
            kind="video",
            count=1,
            budget_s=10,
            on_first_media=seen.append,
            read_listing=read,
        )
    assert "migrated.agent_only.video_named_by_listing" in [e["event"] for e in logs]
    assert media.uuid == NEW_CLIP
    assert media.src == "https://flow.google.com/asb/opaque-100"
    assert seen == [NEW_CLIP]


@pytest.mark.asyncio
async def test_a_listing_record_older_than_the_submit_is_not_this_run_1354(page: Page) -> None:
    """An idle agent that only re-renders the OLD tile to `/asb/` must not hand it back."""
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    read = _listing(_listed("opaque-100", OLD_CLIP, created=time.time() - 3600))
    with pytest.raises(TransportTimeoutError) as exc_info:
        await aoc.AgentOnlyComposer().generate(
            page, "x", kind="video", count=1, budget_s=2, read_listing=read
        )
    # The exit 9 says where the run stopped, not only that it did.
    detail = str(exc_info.value.detail)
    assert f"the listed record {OLD_CLIP} is unfinished or not this run's" in detail
    assert "pending seen: True" in detail
    assert "listing reads: " in detail


@pytest.mark.asyncio
async def test_an_unfinished_or_unlisted_record_keeps_polling_1354(page: Page) -> None:
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    running = _listing(_listed("opaque-100", NEW_CLIP, created=time.time(), status=2))
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(
            page, "x", kind="video", count=1, budget_s=2, read_listing=running
        )
    # Re-read on a throttle, never once per poll: each read opens a tab.
    assert 1 <= len(running.calls) <= 2  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_listing_that_does_not_answer_keeps_polling_1354(page: Page) -> None:
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    silent = _listing(answers=False)
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(
            page, "x", kind="video", count=1, budget_s=2, read_listing=silent
        )
    assert silent.calls  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_named_clip_is_not_looked_up_again_while_its_player_mounts_1354(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing named the clip but the hover `<video>` never mounted: one read, not one
    per throttle window (each opens a tab)."""

    async def not_mounted(*_: Any) -> str:
        return ""  # fast, so several throttle windows pass within the budget

    monkeypatch.setattr(aoc.AgentOnlyComposer, "_hover_video_src", not_mounted)
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    read = _listing(_listed("opaque-100", NEW_CLIP, created=time.time()))
    seen: list[str] = []
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(
            page,
            "x",
            kind="video",
            count=1,
            budget_s=4,
            on_first_media=seen.append,
            read_listing=read,
        )
    assert len(read.calls) == 1  # type: ignore[attr-defined]
    # The billed clip is reported early even though the run then timed out on its player.
    assert seen == [NEW_CLIP]


@pytest.mark.asyncio
async def test_a_head_that_changes_during_the_listing_read_is_not_paired_with_it_1354(
    page: Page,
) -> None:
    """The read takes seconds; a tile that became newest meanwhile must not be downloaded
    under the id the listing gave for the tile before it."""
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    record = _listed("opaque-100", NEW_CLIP, created=time.time())

    async def read(budget_s: float) -> Any:
        await page.evaluate(
            """() => { const t = document.createElement('flow-video-tile');
              t.innerHTML = '<img src="https://flow.google.com/asb/opaque-999">';
              t.onmouseenter = () => { if (!t.querySelector('video'))
                t.insertAdjacentHTML('beforeend', '<video src="https://flow.google.com/asb/opaque-999"></video>'); };
              document.getElementById('grid').prepend(t); }"""
        )
        return [None, [[record]]]

    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(
            page, "x", kind="video", count=1, budget_s=3, read_listing=read
        )


def _run(**changes: Any) -> Any:
    run = aoc._Run("video", 60, time.monotonic() + 60, 0, 1, time.time())  # pyright: ignore[reportPrivateUsage]
    run.saw_pending = True
    for key, value in changes.items():
        setattr(run, key, value)
    return run


_HEAD = {"video": "", "img": "https://flow.google.com/asb/opaque-100=s512-rw"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"saw_pending": False},  # the head changed before this run's clip ever queued
        {"seen_before": frozenset({"opaque-100"})},  # that tile was on the page before
    ],
    ids=["never-pending", "token-before-submit"],
)
async def test_the_listing_is_not_read_for_a_tile_that_cannot_be_this_run_1354(
    changes: dict[str, Any],
) -> None:
    read = _listing(_listed("opaque-100", NEW_CLIP, created=time.time()))
    got = await aoc.AgentOnlyComposer._listed_uuid(_HEAD, _run(**changes), read)  # pyright: ignore[reportPrivateUsage]
    assert got is None
    assert read.calls == []  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_listed_clip_already_named_before_the_submit_is_not_this_run_1354() -> None:
    """Clock-free guard: the record names a media id the page showed before the submit."""
    read = _listing(_listed("opaque-100", OLD_CLIP, created=time.time()))
    run = _run(seen_before=frozenset({OLD_CLIP}))
    assert await aoc.AgentOnlyComposer._listed_uuid(_HEAD, run, read) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_record_with_no_creation_time_is_not_this_run_1354() -> None:
    record = _listed("opaque-100", NEW_CLIP, created=0)
    record[5][0] = None
    run = _run()
    assert await aoc.AgentOnlyComposer._listed_uuid(_HEAD, run, _listing(record)) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_without_a_listing_reader_an_all_asb_clip_still_times_out_1354(
    page: Page,
) -> None:
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    with pytest.raises(TransportTimeoutError):
        await aoc.AgentOnlyComposer().generate(page, "x", kind="video", count=1, budget_s=2)


@pytest.mark.asyncio
async def test_run_agent_video_reads_the_project_listing_for_an_all_asb_clip_1354(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    asked: list[str] = []

    async def read_project_listing(_page: Any, project_id: str, *, budget_s: float) -> Any:
        asked.append(project_id)
        return [None, [[_listed("opaque-100", NEW_CLIP, created=time.time())]]]

    monkeypatch.setattr(aoc, "read_project_listing", read_project_listing)
    await _load(page, kind="video", readyMedia="asb", optionAsb=True)
    seen: list[str] = []
    result = await aoc.run_agent_video(
        page,
        video_api.GenerateVideoRequest(prompt="x"),
        project_id="p1",
        save=AsyncMock(),
        poll_timeout_s=10,
        download=False,
        on_started=lambda s: seen.append(s.media_id),
    )
    assert asked and set(asked) == {"p1"}
    assert seen == [NEW_CLIP]
    assert result.status.media_id == NEW_CLIP


# --- download: the finished tile's src, redirects only to Google video hosts ----------------


class _Resp:
    def __init__(self, url: str, status: int, body: bytes) -> None:
        self.url, self.status, self._body = url, status, body

    async def body(self) -> bytes:
        return self._body


def _page_answering(resp: _Resp) -> Any:
    page = MagicMock()

    async def get(*_: Any, **__: Any) -> _Resp:
        return resp

    page.request.get = get
    return page


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16


def _saver(out_dir: Path) -> Any:
    """A local stand-in for the transport's `_save_clip` (#1003)."""

    async def save(media_id: str, body: bytes) -> Path:
        path = out_dir / f"{media_id}.mp4"
        path.write_bytes(body)
        return path

    return save


@pytest.mark.asyncio
async def test_an_asb_src_redirected_to_googlevideo_downloads(tmp_path: Any) -> None:
    page = _page_answering(_Resp("https://rr2---sn-x.googlevideo.com/videoplayback?x=1", 200, MP4))
    path = await aoc.download_video(
        page, "https://flow.google.com/asb/opaque", "u-1", _saver(tmp_path)
    )
    assert path.name == "u-1.mp4" and path.read_bytes() == MP4


@pytest.mark.asyncio
async def test_a_redirect_off_google_is_refused(tmp_path: Any) -> None:
    from gflow_cli.errors import WireFormatError

    page = _page_answering(_Resp("https://evil.example/v.mp4", 200, MP4))
    with pytest.raises(WireFormatError, match="evil.example"):
        await aoc.download_video(
            page, "https://flow.google.com/asb/opaque", "u-1", _saver(tmp_path)
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_a_redirect_to_plain_http_on_the_video_cdn_is_refused(tmp_path: Any) -> None:
    from gflow_cli.errors import WireFormatError

    page = _page_answering(_Resp("http://rr2---sn-x.googlevideo.com/v", 200, MP4))
    with pytest.raises(WireFormatError, match="redirected"):
        await aoc.download_video(
            page, "https://flow.google.com/asb/opaque", "u-1", _saver(tmp_path)
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_a_body_that_is_not_an_mp4_is_refused(tmp_path: Any) -> None:
    from gflow_cli.errors import WireFormatError

    page = _page_answering(_Resp("https://rr2---sn-x.googlevideo.com/v", 200, b"<html>nope"))
    with pytest.raises(WireFormatError, match="MP4"):
        await aoc.download_video(
            page, "https://flow.google.com/asb/opaque", "u-1", _saver(tmp_path)
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("src", "resp", "reason"),
    [
        ("https://evil.example/asb/x", None, "host-not-listed"),
        (
            "https://flow.google.com/asb/opaque",
            _Resp("https://evil.example/v.mp4", 200, MP4),
            "host-not-listed",
        ),
        (
            "https://flow.google.com/asb/opaque",
            _Resp("http://googlevideo.com/v", 200, MP4),
            "not-https",
        ),
        (
            "https://flow.google.com/asb/opaque",
            _Resp("https://rr2.googlevideo.com/v", 403, b""),
            None,
        ),
        (
            "https://flow.google.com/asb/opaque",
            _Resp("https://rr2.googlevideo.com/v", 200, b"no"),
            None,
        ),
    ],
    ids=["refused-src", "off-google", "plain-http", "http-403", "not-an-mp4"],
)
async def test_a_refused_clip_says_it_is_paid_for_and_how_to_recover_it(
    tmp_path: Any, src: str, resp: Any, reason: str | None
) -> None:
    """The clip is finished and billed: advice to generate again would charge it twice (#2272)."""
    from gflow_cli.api.transports._common import recoverable_clip_hint
    from gflow_cli.errors import WireFormatError

    with pytest.raises(WireFormatError) as refused:
        await aoc.download_video(_page_answering(resp), src, "u-1", _saver(tmp_path))

    assert refused.value.charged == "yes"
    assert refused.value.refusal_reason == reason
    if reason is None:
        assert refused.value.remediation == recoverable_clip_hint("u-1")
    else:  # the free recovery applies the same host list (#2279)
        assert "clip u-1 is in your Flow project" in refused.value.remediation
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_a_connection_lost_while_reading_the_clip_is_typed_and_link_free(
    tmp_path: Any,
) -> None:
    import traceback

    import playwright.async_api as engine

    from gflow_cli.api.transports._common import recoverable_clip_hint
    from gflow_cli.errors import MediaDownloadError

    resp = _Resp("https://rr2.googlevideo.com/v", 200, MP4)
    resp.body = AsyncMock(side_effect=engine.Error("GET https://x/y?Signature=SECRET"))  # type: ignore[method-assign]

    with pytest.raises(MediaDownloadError) as lost:
        await aoc.download_video(
            _page_answering(resp), "https://flow.google.com/asb/opaque", "u-1", _saver(tmp_path)
        )

    details = lost.value.to_problem_details()
    assert (details["charged"], lost.value.retryable) == ("yes", False)
    assert lost.value.remediation == recoverable_clip_hint("u-1")
    assert "SECRET" not in "".join(traceback.format_exception(lost.value))


@pytest.mark.asyncio
async def test_a_non_google_src_is_never_requested(tmp_path: Any) -> None:
    from gflow_cli.errors import WireFormatError

    page = MagicMock()
    with pytest.raises(WireFormatError):
        await aoc.download_video(page, "https://evil.example/asb/x", "u-1", _saver(tmp_path))
    page.request.get.assert_not_called()


# --- Agent settings: apply, restore --------------------------------------------------------


@pytest.mark.asyncio
async def test_defaults_and_confirm_are_restored_after_a_run(page: Page) -> None:
    await _load(page)
    composer = aoc.AgentOnlyComposer()
    snap = await composer.apply_defaults(
        page,
        section="video",
        aspect_ligature="crop_9_16",
        count=2,
        model=VIDEO_MODEL_MENU_MATCHERS[video_api.VideoModel.VEO_3_1_LITE],
        confirm="never",
    )
    await composer.restore_defaults(page, snap)
    saves = (await _log(page))["saves"]
    assert len(saves) == 2
    applied, restored = saves
    assert applied["groups"][2:] == [1, 1]
    assert applied["models"]["video"] == "Veo 3.1 - Lite"
    assert applied["confirm"] == 1
    assert restored["groups"] == [0, 1, 0, 0]
    assert restored["models"]["video"] == "Omni 1.1 Flash"
    assert restored["confirm"] == 0, "the account's original confirm choice is restored"


@pytest.mark.asyncio
async def test_a_radio_that_updates_after_the_click_still_restores(page: Page) -> None:
    """Live 2026-09-15: restore read `aria-checked` in the click's own tick and failed."""
    await _load(page, radioLagMs=300)
    composer = aoc.AgentOnlyComposer()
    snap = await composer.apply_defaults(
        page,
        section="image",
        aspect_ligature="crop_portrait",
        count=2,
        model=None,
        confirm="account",
    )
    await composer.restore_defaults(page, snap)
    assert (await _log(page))["saves"][-1]["groups"] == [0, 1, 0, 0]


@pytest.mark.asyncio
async def test_a_failed_apply_discards_the_draft_instead_of_leaving_the_pane_open(
    page: Page,
) -> None:
    """Review finding: an apply that fails before Save left the pane open with the run's
    unsaved radios, so the next run in the session would snapshot them as the originals."""
    from gflow_cli.api.transports.migrated_composer import ModelMenuMatcher
    from gflow_cli.errors import ConfigurationError

    await _load(page)
    with pytest.raises(ConfigurationError):
        await aoc.AgentOnlyComposer().apply_defaults(
            page,
            section="video",
            aspect_ligature="crop_9_16",
            count=3,
            model=ModelMenuMatcher("A model Flow does not offer"),
            confirm="account",
        )
    assert await page.locator("flow-settings-view").count() == 0
    assert (await _log(page))["saves"] == []


@pytest.mark.asyncio
async def test_a_failed_restore_discards_the_draft_too(page: Page) -> None:
    """Review finding 1: a restore that failed mid-pane left it open, and the next run's
    snapshot took this run's values for the account's originals."""
    from gflow_cli.errors import ConfigurationError

    await _load(page)
    composer = aoc.AgentOnlyComposer()
    snap = aoc.DefaultsSnapshot(
        section="video", aspect_index=1, count_index=0, model_text="Gone from the menu"
    )
    with pytest.raises(ConfigurationError):
        await composer.restore_defaults(page, snap)
    assert await page.locator("flow-settings-view").count() == 0
    assert (await _log(page))["saves"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [{"deadMenu": True}, {"noMenu": True}])
async def test_a_model_choice_that_does_not_take_is_drift_not_a_silent_old_model(
    page: Page, scenario: dict[str, Any]
) -> None:
    """Review: an unconfirmed menu click would generate, and bill, on the previous model."""
    await _load(page, **scenario)
    with pytest.raises(UiSelectorDriftError, match="model") as info:
        await aoc.AgentOnlyComposer().apply_defaults(
            page,
            section="video",
            aspect_ligature="crop_9_16",
            count=1,
            model=VIDEO_MODEL_MENU_MATCHERS[video_api.VideoModel.VEO_3_1_LITE],
            confirm="account",
        )
    assert (await _log(page))["saves"] == []
    assert await page.locator("flow-settings-view").count() == 0
    assert info.value.charged == "no"  # #1320: settings are bound before any submit


@pytest.mark.asyncio
@pytest.mark.parametrize(("confirm", "saved"), [("always", 0), ("never", 1)])
async def test_confirm_is_chosen_by_the_radio_value_not_its_position(
    page: Page, confirm: aoc.Confirm, saved: int
) -> None:
    """Measured 2026-09-16: Always is value 1, Never is value 2. Swap the DOM order and the
    choice must still land on the right one."""
    await _load(page)
    await page.evaluate("document.getElementById('tune').click()")
    await page.evaluate(
        "(() => { const g = document.querySelector('mat-radio-group');"
        " g.prepend(g.lastElementChild); })()"
    )
    await aoc.AgentOnlyComposer().apply_defaults(
        page, section="image", aspect_ligature="crop_16_9", count=1, model=None, confirm=confirm
    )
    (applied,) = (await _log(page))["saves"]
    assert applied["confirm"] == saved


@pytest.mark.asyncio
async def test_account_confirm_leaves_the_radio_alone(page: Page) -> None:
    await _load(page)
    await aoc.AgentOnlyComposer().apply_defaults(
        page,
        section="image",
        aspect_ligature="crop_portrait",
        count=1,
        model=IMAGE_MODEL_MENU_MATCHERS[image_api.Model.NARWHAL],
        confirm="account",
    )
    (applied,) = (await _log(page))["saves"]
    assert applied["confirm"] == 0
    assert applied["groups"][:2] == [3, 0]


@pytest.mark.asyncio
async def test_defaults_are_restored_when_generation_fails(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="image", idle=True)
    request = image_api.GenerateImageRequest(prompt="x", aspect=image_api.Aspect.SQUARE)
    with pytest.raises(FlowAgentUiError):
        await aoc.run_agent_images(page, request, project_id="p1")
    saves = (await _log(page))["saves"]
    assert len(saves) == 2
    assert saves[0]["groups"][:2] == [2, 0]
    assert saves[-1]["groups"] == [0, 1, 0, 0]


@pytest.mark.asyncio
async def test_run_agent_video_reports_the_clip_early_and_returns_it(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The early media id is the crash-recovery record; an async callback must be awaited."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="video", optionEarly=True)
    seen: list[str] = []

    async def on_started(started: video_api.VideoStarted) -> None:
        seen.append(f"{started.project_id}:{started.media_id}")

    result = await aoc.run_agent_video(
        page,
        video_api.GenerateVideoRequest(prompt="x"),
        project_id="p1",
        save=AsyncMock(),
        poll_timeout_s=10,
        download=False,
        on_started=on_started,
    )
    assert seen == ["p1:00000000-0000-4000-8000-000000000100"]
    assert result.status.media_id == "00000000-0000-4000-8000-000000000100"
    assert len((await _log(page))["saves"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["generate", "download"])
async def test_untyped_error_after_first_media_names_the_clip_1761(
    page: Page, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    """#1761: once the clip appeared, an untyped failure names it, with no callback set."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="video", optionEarly=True)
    boom = RuntimeError("collection broke")
    clip = "00000000-0000-4000-8000-000000000100"

    async def failing_generate(_self: Any, *_a: Any, on_first_media: Any, **_k: Any) -> Any:
        on_first_media(clip)
        raise boom

    async def failing_download(*_a: Any, **_k: Any) -> Any:
        raise boom

    if stage == "generate":
        monkeypatch.setattr(aoc.AgentOnlyComposer, "generate", failing_generate)
    else:
        monkeypatch.setattr(aoc, "download_video", failing_download)
    with pytest.raises(RuntimeError) as info:
        await aoc.run_agent_video(
            page,
            video_api.GenerateVideoRequest(prompt="x"),
            project_id="p1",
            save=AsyncMock(),
            poll_timeout_s=10,
            download=True,
            on_started=None,
        )
    assert info.value is boom
    assert getattr(boom, "completed_media_ids", None) == [clip]


@pytest.mark.asyncio
async def test_a_failed_restore_is_logged_and_never_hides_the_result(
    page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Credits were spent and the images exist: a restore failure is reported, not raised."""
    from structlog.testing import capture_logs

    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()

    async def broken(*_: Any, **__: Any) -> None:
        raise UiSelectorDriftError(detail="restore broke")

    monkeypatch.setattr(aoc.AgentOnlyComposer, "restore_defaults", broken)
    await _load(page, kind="image")
    with capture_logs() as logs:
        images = await aoc.run_agent_images(
            page, image_api.GenerateImageRequest(prompt="x"), project_id="p1"
        )
    assert len(images) == 1
    (failed,) = [e for e in logs if e["event"] == "migrated.agent_only.defaults_restore_failed"]
    assert failed["section"] == "image"


# --- routing: the migrated entry points hand an agent-only page to this driver -------------


@pytest.mark.asyncio
async def test_run_images_and_run_video_route_the_agent_only_composer_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports import migrated_composer as mc

    async def agent_only(*_: Any, **__: Any) -> str:
        return "agent_only"

    async def fake_images(*_: Any, **kw: Any) -> list[str]:
        return [f"images:{kw['project_id']}"]

    async def fake_video(*_: Any, **kw: Any) -> str:
        return f"video:{kw['project_id']}"

    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", agent_only)
    monkeypatch.setattr(aoc, "run_agent_images", fake_images)
    monkeypatch.setattr(aoc, "run_agent_video", fake_video)
    page = MagicMock(url="https://flow.google.com/project/p1")

    images = await mc.run_images(page, image_api.GenerateImageRequest(prompt="x"), project_id="p1")
    video = await mc.run_video(
        page,
        video_api.GenerateVideoRequest(prompt="x"),
        project_id="p1",
        save=AsyncMock(),
        poll_timeout_s=5,
        download=False,
        on_started=None,
    )
    assert images == ["images:p1"]
    assert video == "video:p1"
    page.reload.assert_not_called()  # requests the agent-only composer takes never reload


@pytest.mark.asyncio
async def test_a_form_only_the_agent_composer_takes_is_not_refused_up_front(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live 2026-09-15: `--aspect 3:4` exited 36 before the page was opened, because the
    classic pane has no 3:4 radio. The agent-only pane does, so that refusal belongs to
    the classic composer only. Since v0.82 the classic pane has 3:4 too (#864), so the
    classic-only refusal is simulated to keep the routing guarded."""
    from gflow_cli.api.transports import migrated_composer as mc

    monkeypatch.setattr(mc, "_unported_image_form", lambda _r: "the 3:4 aspect ratio")

    async def agent_only(*_: Any, **__: Any) -> str:
        return "agent_only"

    async def fake_images(*_: Any, **__: Any) -> list[str]:
        return ["driven"]

    async def classic(*_: Any, **__: Any) -> str:
        return "classic"

    request = image_api.GenerateImageRequest(
        prompt="x", aspect=image_api.Aspect.PORTRAIT_THREE_FOUR
    )
    page = MagicMock(url="https://flow.google.com/project/p1")
    monkeypatch.setattr(aoc, "run_agent_images", fake_images)

    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", agent_only)
    assert await mc.run_images(page, request, project_id="p1") == ["driven"]

    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", classic)
    with pytest.raises(FlowHostMigratedError, match="aspect"):
        await mc.run_images(page, request, project_id="p1")


# --- refused before touching the page -------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_",
    [
        image_api.GenerateImageRequest(prompt="x", ref_paths=(MagicMock(),)),
        image_api.GenerateImageRequest(prompt="x", reference_entities=("e1",)),
        # Names only: nothing here attaches a character, so driving on would bill without it.
        image_api.GenerateImageRequest(prompt="x", reference_entity_names=("Ada",)),
        image_api.GenerateImageRequest(prompt="x", model=image_api.Model.IMAGEN_3_5),
    ],
)
async def test_unported_image_forms_are_refused(request_: Any) -> None:
    page = MagicMock()
    with pytest.raises(FlowHostMigratedError):
        await aoc.run_agent_images(page, request_, project_id="p1")
    page.locator.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("aspect", "token"),
    [
        (image_api.Aspect.PORTRAIT_FOUR_FIVE, "4:5"),
        (image_api.Aspect.LANDSCAPE_TWENTY_ONE_NINE, "21:9"),
    ],
)
async def test_dropdown_only_image_aspect_is_refused_pre_submit_on_agent_only(
    aspect: image_api.Aspect, token: str
) -> None:
    from gflow_cli.errors import ConfigurationError

    page = MagicMock()
    request = image_api.GenerateImageRequest(prompt="x", aspect=aspect)
    with pytest.raises(ConfigurationError, match=token) as ei:
        await aoc.run_agent_images(page, request, project_id="p1")
    assert ei.value.charged == "no"
    assert ei.value.retryable is False
    assert "16:9, 9:16, 1:1, 4:3, 3:4" in ei.value.detail
    page.locator.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"mode": video_api.Mode.I2V, "start_image": MagicMock()},
        {"count": 2},
        {"aspect": video_api.Aspect.SQUARE},
        {"reference_entities": ("e1",)},
        {"reference_entity_names": ("Ada",)},
        # The agent pane has no resolution control: driving on would silently drop it.
        {"resolution": "720p"},
        # Load-bearing: Omni 1.2 IS in the menu matchers (they are built from the labels),
        # so only its own branch stops the agent pane driving an unmeasured model.
        {"model": video_api.VideoModel.OMNI_1_2_FLASH},
    ],
)
async def test_unported_video_forms_are_refused(changes: dict[str, Any]) -> None:
    import dataclasses

    base = video_api.GenerateVideoRequest(prompt="x")
    request = dataclasses.replace(base, **changes)
    page = MagicMock()
    with pytest.raises(FlowHostMigratedError):
        await aoc.run_agent_video(
            page,
            request,
            project_id="p1",
            save=AsyncMock(),
            poll_timeout_s=5,
            download=False,
            on_started=None,
        )
    page.locator.assert_not_called()


@pytest.mark.asyncio
async def test_a_names_only_character_routed_to_the_agent_composer_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The classic composer attaches a named character; the agent-only one cannot, so a
    request it is routed to refuses (exit 36) rather than billing without the character."""
    from gflow_cli.api.transports import migrated_composer as mc

    async def agent_only(*_: Any, **__: Any) -> str:
        return "agent_only"

    from gflow_cli.api.transports import _mc_editor_gate

    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", agent_only)
    monkeypatch.setattr(_mc_editor_gate, "AGENT_ONLY_RELOAD_WAIT_S", 0)
    page = MagicMock(url="https://flow.google.com/project/p1", reload=AsyncMock())
    with pytest.raises(FlowHostMigratedError, match="character"):
        await mc.run_images(
            page,
            image_api.GenerateImageRequest(prompt="x", reference_entity_names=("Ada",)),
            project_id="p1",
        )
    assert page.reload.await_count == mc.AGENT_ONLY_RELOADS
    with pytest.raises(FlowHostMigratedError, match="character"):
        await mc.run_video(
            page,
            video_api.GenerateVideoRequest(prompt="x", reference_entity_names=("Ada",)),
            project_id="p1",
            save=AsyncMock(),
            poll_timeout_s=5,
            download=False,
            on_started=None,
        )
    assert page.reload.await_count == 2 * mc.AGENT_ONLY_RELOADS  # the video gate reloads too
    page.locator.assert_not_called()


# --- Playwright failures become typed errors ------------------------------------------------


def _clicks_time_out() -> MagicMock:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    page = MagicMock()
    loc = MagicMock()
    loc.count = AsyncMock(return_value=0)
    loc.click = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 5000ms exceeded"))
    loc.last = loc.first = loc
    loc.locator.return_value = loc
    loc.nth.return_value = loc
    loc.element_handle = AsyncMock(return_value=MagicMock(name="approved_gate_handle"))
    page.locator.return_value = loc
    page.wait_for_function = AsyncMock()
    return page


@pytest.mark.asyncio
async def test_an_approve_click_that_times_out_is_an_after_submit_failure() -> None:
    """The gate is answered AFTER the submit: a raw timeout would read as retryable drift."""
    with pytest.raises(FlowAgentUiError) as exc:
        await aoc.AgentOnlyComposer()._approve_gate(_clicks_time_out(), 0)  # pyright: ignore[reportPrivateUsage]
    _assert_not_retried(exc.value)


@pytest.mark.asyncio
async def test_a_reject_that_does_not_take_keeps_the_after_submit_advice() -> None:
    """'Nothing was approved' is only said once the gate is seen to turn read-only."""
    page = _clicks_time_out()
    assert await aoc.AgentOnlyComposer()._reject_gate(page, 0) is False  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("title", "count", "expected"),
    [
        ("Would you like me to kick off this 1 video generation, costing 10 credits?", 1, False),
        ("Сгенерировать 1 видео за бонусы (10)?", 1, False),
        ("Would you like me to kick off these 2 video generations, costing 20 credits?", 1, True),
        # A digit the prompt put in the title can only make it refuse, never approve.
        ("Kick off 1 clip of Scene 1 and 3 more, costing 40 credits?", 1, True),
        ("Would you like me to kick off this 1", 1, None),  # half rendered: no credits yet
        ("Shall I go ahead?", 1, None),
        ("", 1, None),
    ],
)
def test_gate_quotes_more(title: str, count: int, expected: bool | None) -> None:
    assert aoc.gate_quotes_more(title, count) is expected


@pytest.mark.asyncio
async def test_an_approved_gate_that_never_turns_read_only_is_drift() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    page = _clicks_time_out()
    loc = page.locator.return_value
    loc.click = AsyncMock()
    loc.nth.return_value = loc
    page.wait_for_function = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout exceeded"))
    with pytest.raises(UiSelectorDriftError, match="did not turn read-only"):
        await aoc.AgentOnlyComposer()._approve_gate(page, 0)  # pyright: ignore[reportPrivateUsage]
    assert {c.args for c in loc.nth.call_args_list} == {(0,)}  # the gate that was read
    # It waits on the approved gate's own element, not an index that can re-resolve.
    assert page.wait_for_function.await_args.kwargs["arg"] is loc.element_handle.return_value
    assert loc.element_handle.await_args.kwargs["timeout"] == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("counts", "missing"),
    [([0], "editor"), ([1, 0], "submit")],  # editor, submit
)
async def test_a_missing_editor_or_submit_is_drift_before_anything_is_sent(
    counts: list[int], missing: str
) -> None:
    page = _clicks_time_out()
    loc = page.locator.return_value
    loc.count = AsyncMock(side_effect=counts)
    loc.first.is_visible = AsyncMock(return_value=False)  # no credits warning shown (#745)
    loc.click = AsyncMock()
    page.keyboard = MagicMock(press=AsyncMock(), insert_text=AsyncMock())
    with pytest.raises(UiSelectorDriftError, match=f"{missing} .* missing") as info:
        await aoc.AgentOnlyComposer()._submit(page, "a cat")  # pyright: ignore[reportPrivateUsage]
    assert loc.click.await_count == (len(counts) > 1)
    assert info.value.charged == "no"  # #1320: the submit was never clicked


@pytest.mark.asyncio
async def test_a_pane_click_that_times_out_is_drift() -> None:
    page = _clicks_time_out()
    page.locator.return_value.count = AsyncMock(side_effect=[0, 1])
    with pytest.raises(UiSelectorDriftError):
        await aoc.AgentOnlyComposer()._open_pane(page)  # pyright: ignore[reportPrivateUsage]


# --- image size and orientation -------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_size_probe_that_raises_is_unknown_not_fatal() -> None:
    from playwright.async_api import Error as PlaywrightError
    from structlog.testing import capture_logs

    page = MagicMock()
    page.evaluate = AsyncMock(side_effect=PlaywrightError("Target closed"))
    with capture_logs() as logs:
        size = await aoc._natural_size(page, "https://flow.google.com/asb/x=s0")  # pyright: ignore[reportPrivateUsage]
    assert size == (0, 0)
    (warned,) = [e for e in logs if e["event"] == "migrated.agent_only.image_size_unknown"]
    assert warned["src_kind"] == "flow.google.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("src", ["", "not-a-url"])
async def test_an_odd_src_does_not_crash_the_size_warning(src: str) -> None:
    page = MagicMock()
    page.evaluate = AsyncMock(return_value=[0, 0])
    assert await aoc._natural_size(page, src) == (0, 0)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("aspect", "size"),
    [
        (image_api.Aspect.PORTRAIT, (1200, 896)),
        (image_api.Aspect.SQUARE, (1024, 1024)),
        (image_api.Aspect.LANDSCAPE, (0, 0)),  # unknown size
    ],
)
async def test_an_image_in_the_wrong_orientation_is_kept_with_its_size(
    page: Page,
    monkeypatch: pytest.MonkeyPatch,
    aspect: image_api.Aspect,
    size: tuple[int, int],
) -> None:
    """PREDICT mitigation 2: the directive asks for an aspect the agent may ignore. The
    run is already billed and the file is valid, so the image is kept; the aspect is
    checked on the saved file, like every other image path (#1534)."""
    from gflow_cli.config import reset_settings

    async def sized(*_: Any) -> tuple[int, int]:
        return size

    monkeypatch.setattr(aoc, "_natural_size", sized)
    monkeypatch.setenv("GFLOW_CLI_AGENT_CONFIRM", "account")
    reset_settings()
    await _load(page, kind="image")
    (image,) = await aoc.run_agent_images(
        page, image_api.GenerateImageRequest(prompt="x", aspect=aspect), project_id="p1"
    )
    assert image.dimensions == size


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        # The measured 2026-10-04 tile src: a 512-px WebP preview -> the original size.
        (
            "https://flow.google.com/asb/ANqv_x-Y1=s512-rw",
            "https://flow.google.com/asb/ANqv_x-Y1=s0",
        ),
        (
            "https://flow.google.com/asb/ANqvTOKEN=w286-h512",
            "https://flow.google.com/asb/ANqvTOKEN=s0",
        ),
        # No size spec, a query string, or a non-/asb/ CDN URL: left alone.
        ("https://flow.google.com/asb/ANqvTOKEN", "https://flow.google.com/asb/ANqvTOKEN"),
        (
            "https://flow.google.com/asb/ANqvTOKEN=s512?x=1",
            "https://flow.google.com/asb/ANqvTOKEN=s512?x=1",
        ),
        (
            "https://flow-content.google/image/0f0e0d0c-0b0a-0908-0706-050403020100?Expires=1",
            "https://flow-content.google/image/0f0e0d0c-0b0a-0908-0706-050403020100?Expires=1",
        ),
        ("", ""),
    ],
)
def test_full_size_src_asks_asb_for_the_original_size(src: str, expected: str) -> None:
    assert aoc._full_size_src(src) == expected  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    "src",
    [
        "https://flow.google.com" + "/asb/x" * 50_000 + "=",  # many /asb/, no valid spec
        "https://" + "/asb/=" * 50_000 + "!",  # many '=' inside the path
        "https://flow.google.com/asb/" + "a" * 200_000 + "=s0!",
    ],
    ids=["many-asb", "many-eq", "long-id"],
)
def test_full_size_src_stays_linear_on_a_hostile_src(src: str) -> None:
    # The regex this replaced backtracked on shapes like these (Sonar S8786).
    started = time.perf_counter()
    assert aoc._full_size_src(src) == src  # pyright: ignore[reportPrivateUsage]
    assert time.perf_counter() - started < 0.5
