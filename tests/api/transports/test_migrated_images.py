"""Image generation on Flow's migrated Angular composer (#639)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import structlog
from playwright.async_api import Error as PwError
from playwright.async_api import TimeoutError as PwTimeout

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.image import (
    AgentInstruction,
    Aspect,
    GenerateImageRequest,
    ImageRef,
    Model,
)
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.errors import (
    EXIT_CODE_MAP,
    FlowHostMigratedError,
    NetworkError,
    TransportTimeoutError,
    WireFormatError,
)
from tests.api.transports._ogiz0b import submit_body

MEDIA = "11111111-1111-4111-8111-111111111111"
WORKFLOW = "22222222-2222-4222-8222-222222222222"
PROJECT = "33333333-3333-4333-8333-333333333333"
REFERENCE = "44444444-4444-4444-8444-444444444444"
URL = f"https://flow-content.google/image/{MEDIA}?Expires=1&Signature=secret"


def image_payload(*, reference: str | None = None) -> list[Any]:
    reference_bits: list[Any] = [] if reference is None else [[[None, 1, reference]]]
    media = [
        MEDIA,
        None,
        WORKFLOW,
        None,
        None,
        None,
        [
            [
                None,
                12345,
                None,
                None,
                None,
                None,
                1,
                "a blue cup",
                25,
                None,
                None,
                WORKFLOW,
                None,
                URL,
                3,
                [None, None, [["a blue cup"]], reference_bits],
                None,
                MEDIA,
            ],
            None,
            [1376, 768],
        ],
    ]
    workflow = [
        WORKFLOW,
        None,
        None,
        ["Blue cup", [1, 2], None, None, MEDIA, "batch", [3, 4]],
        PROJECT,
    ]
    return [[[media]], [[workflow]]]


def _request(**changes: Any) -> GenerateImageRequest:
    values: dict[str, Any] = {"prompt": "a blue cup"}
    values.update(changes)
    return GenerateImageRequest(**values)


def test_image_records_parse_the_measured_ogiz0b_shape() -> None:
    from gflow_cli.api.transports.batchexecute import image_records

    records = image_records("ogiZ0b", image_payload(reference=REFERENCE))
    assert len(records) == 1
    record = records[0]
    assert record.media_id == MEDIA
    assert record.workflow_id == WORKFLOW
    assert record.project_id == PROJECT
    assert record.seed == 12345
    assert record.prompt == "a blue cup"
    assert record.image_url == URL
    assert record.dimensions == (1376, 768)
    assert record.display_name == "Blue cup"


def test_image_records_reject_unknown_envelopes_without_leaking_tokens() -> None:
    from gflow_cli.api.transports.batchexecute import image_records

    token = "A" * 180
    with pytest.raises(WireFormatError) as info:
        image_records("ogiZ0b", ["changed", token])
    assert token not in str(info.value)
    assert info.value.route == "batchexecute:ogiZ0b"


def test_unported_image_forms_are_named_and_refused_pre_submit() -> None:
    from gflow_cli.api.transports.migrated_composer import _unported_image_form

    local = Path("reference.png")
    assert _unported_image_form(_request()) is None
    assert _unported_image_form(_request(ref_paths=(local,))) is None
    assert _unported_image_form(_request(refs=(ImageRef(REFERENCE),))) == (
        "a Flow media UUID from outside this --project (not sent over direct HTTP)"
    )
    # #723: characters attach through the `@` picker and are verified as entity chips.
    assert (
        _unported_image_form(
            _request(reference_entities=("entity-1",), reference_entity_names=("Hero",)),
        )
        is None
    )
    assert _unported_image_form(_request(reference_entity_names=("Hero",))) is None
    # The picker finds a character by name: an id with no name has nothing to type, and
    # must be refused rather than skip the attach and drop the character (#979 review).
    assert _unported_image_form(_request(reference_entities=("entity-1",))) == (
        "a character given by entity id without a name"
    )
    assert (
        _unported_image_form(_request(instructions=(AgentInstruction(text="keep it blue"),)))
        == "Agent instructions"
    )
    assert _unported_image_form(_request(model=Model.IMAGEN_3_5)) is not None


def test_every_image_aspect_flow_renders_is_offered() -> None:
    """All 14 of gflow's image aspects are allowed through `_unported_image_form` (#1967).

    The 5 legacy radios (`crop_16_9`, `crop_landscape`, `crop_square`, `crop_portrait`,
    `crop_9_16`) remain pinned in `IMAGE_ASPECT_LIGATURE_MEASURED`; the 9 additional ratios
    are bound via Flow's aspect dropdown (and refused pre-submit with exit 11 if the account
    only renders the 5-radio pane).
    """
    from gflow_cli.api.transports.migrated_composer import (
        IMAGE_ASPECT_LIGATURE,
        IMAGE_ASPECT_LIGATURE_MEASURED,
        _unported_image_form,
    )

    assert IMAGE_ASPECT_LIGATURE_MEASURED == frozenset(
        {
            Aspect.LANDSCAPE,
            Aspect.PORTRAIT,
            Aspect.SQUARE,
            Aspect.LANDSCAPE_FOUR_THREE,
            Aspect.PORTRAIT_THREE_FOUR,
        }
    )
    assert IMAGE_ASPECT_LIGATURE[Aspect.PORTRAIT_THREE_FOUR] == "crop_portrait"
    for aspect in Aspect:
        assert _unported_image_form(_request(aspect=aspect)) is None, aspect


def test_image_submit_body_requires_every_uploaded_reference() -> None:
    from gflow_cli.api.transports.migrated_composer import _image_body_problem

    body = submit_body(media=(REFERENCE,), model="GEM_PIX_2")
    assert _image_body_problem(body, (REFERENCE,)) is None
    problem = _image_body_problem(body, (REFERENCE, MEDIA))
    assert problem is not None
    assert MEDIA in problem


def test_nano2_submit_accepts_the_beluga_token_nano_banana_2_1_sends() -> None:
    """2.1 replaced 2 in the menu and sends BELUGA (#958, spike 2026-10-08).

    Before this, the default model aborted every image run on those accounts.
    """
    from gflow_cli.api.transports.migrated_composer import _image_body_problem

    for token in ("NARWHAL", "BELUGA"):
        body = submit_body(media=(REFERENCE,), model=token)
        assert _image_body_problem(body, (REFERENCE,), model=Model.NARWHAL) is None, token

    problem = _image_body_problem(
        submit_body(media=(REFERENCE,), model="GEM_PIX_2"), (REFERENCE,), model=Model.NARWHAL
    )
    assert problem is not None
    assert "NARWHAL" in problem

    # BELUGA is nano2's alias only: every other model still needs its own name.
    for other in (Model.GEM_PIX_2, Model.HARBOR_SEAL, Model.BELUGA_THINKING_MED):
        body = submit_body(media=(REFERENCE,))
        assert _image_body_problem(body, (REFERENCE,), model=other) is not None, other

    nb3_body = submit_body(media=(REFERENCE,), model="BELUGA_THINKING_MED")
    assert _image_body_problem(nb3_body, (REFERENCE,), model=Model.BELUGA_THINKING_MED) is None
    # BELUGA is a prefix of BELUGA_THINKING_MED: requesting nano2 must refuse NB3 bodies
    # and prompts merely containing "BELUGA".
    nb3_for_nano2 = _image_body_problem(nb3_body, (REFERENCE,), model=Model.NARWHAL)
    assert nb3_for_nano2 is not None and "NARWHAL" in nb3_for_nano2
    assert _image_body_problem("ogiZ0b BELUGA_THINKING_MED", (), model=Model.NARWHAL) is not None
    assert _image_body_problem("ogiZ0b BELUGA", (), model=Model.NARWHAL) is None
    # A prompt word containing "BELUGA" must not satisfy the model check when entry[5] differs.
    decoy_prompt = submit_body(media=(REFERENCE,), model="GEM_PIX_2").replace(
        " a prompt", " BELUGA"
    )
    assert _image_body_problem(decoy_prompt, (REFERENCE,), model=Model.NARWHAL) is not None


def test_nano2_matches_exactly_one_entry_of_the_live_2_1_menu() -> None:
    from gflow_cli.api.transports.migrated_composer import IMAGE_MODEL_MENU_MATCHERS

    # Measured on denon82 and ffroliva, 2026-10-08 (spike_nano_banana_21_wire.py).
    offered = [
        "🍌 Nano Banana Pro",
        "🍌 Nano Banana 2 Lite",
        "🍌 Nano Banana 2.1",
        "🍌 Nano Banana 3",
    ]
    matcher = IMAGE_MODEL_MENU_MATCHERS[Model.NARWHAL]
    assert [label for label in offered if matcher.matches(label)] == ["🍌 Nano Banana 2.1"]
    nb3_matcher = IMAGE_MODEL_MENU_MATCHERS[Model.BELUGA_THINKING_MED]
    assert [label for label in offered if nb3_matcher.matches(label)] == ["🍌 Nano Banana 3"]
    assert not nb3_matcher.matches("🍌 Nano Banana 3 [Lower Priority]")


def test_nano_banana_2_does_not_match_the_lite_sibling() -> None:
    from gflow_cli.api.transports.migrated_composer import IMAGE_MODEL_MENU_MATCHERS

    matcher = IMAGE_MODEL_MENU_MATCHERS[Model.NARWHAL]
    assert matcher.matches("🍌 Nano Banana 2")
    assert not matcher.matches("🍌 Nano Banana 2 Lite")

    lite_matcher = IMAGE_MODEL_MENU_MATCHERS[Model.HARBOR_SEAL]
    assert lite_matcher.matches("🍌 Nano Banana 2 Lite")
    assert not lite_matcher.matches("🍌 Nano Banana 2")
    assert not lite_matcher.matches("🍌 Nano Banana Pro")


class _HttpImageTransport:
    """An image transport that sends the client's token itself (bearer, evaluate_fetch):
    it does not declare ``uses_page_owned_image_recaptcha``."""

    def __init__(self) -> None:
        self.request: GenerateImageRequest | None = None

    async def generate_images(self, **kwargs: Any) -> list[GeneratedImage]:
        self.request = kwargs["request"]
        return [
            GeneratedImage(
                media_name=MEDIA,
                workflow_id=WORKFLOW,
                seed=1,
                prompt="a blue cup",
                model_name_type="NARWHAL",
                aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
                fife_url=URL,
                dimensions=(1376, 768),
            )
        ]


class _PageOwnedImageTransport(_HttpImageTransport):
    def uses_page_owned_image_recaptcha(self) -> bool:
        return True


async def test_client_skips_legacy_mint_when_the_page_owns_image_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _PageOwnedImageTransport()
    client = FlowApiClient.__new__(FlowApiClient)
    client.profile_dir = Path("no-such-profile")
    client.transport = transport  # type: ignore[assignment]
    client.visibility = BrowserVisibility.HEADED
    mint = AsyncMock(side_effect=AssertionError("legacy mint must not run"))
    monkeypatch.setattr(client, "_mint_recaptcha_token", mint)

    images = await client._drive_images_generation(  # noqa: SLF001
        project_id=PROJECT,
        req=_request(),
        recaptcha_action="imageGeneration",
    )

    assert images[0].media_name == MEDIA
    assert transport.request is not None
    assert transport.request.recaptcha_token == ""
    mint.assert_not_awaited()


async def test_client_keeps_legacy_mint_for_other_image_transports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = _HttpImageTransport()
    client = FlowApiClient.__new__(FlowApiClient)
    client.profile_dir = Path("no-such-profile")
    client.transport = transport  # type: ignore[assignment]
    client.visibility = BrowserVisibility.HEADED
    mint = AsyncMock(return_value="minted")
    monkeypatch.setattr(client, "_mint_recaptcha_token", mint)

    await client._drive_images_generation(  # noqa: SLF001
        project_id=PROJECT,
        req=_request(aspect=Aspect.PORTRAIT),
        recaptcha_action="imageGeneration",
    )

    assert transport.request is not None
    assert transport.request.recaptcha_token == "minted"
    mint.assert_awaited_once_with("imageGeneration")


async def test_client_never_resubmits_a_page_owned_image_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1010: for a page-owned transport the call IS the billed click, so a client retry
    re-ran the whole submit. A lost reply body made one `--count 1` run leave two images
    in the project and report one (spike 2026-10-21)."""
    from playwright.async_api import Error as PlaywrightError

    calls: list[int] = []

    class _LostBody(_PageOwnedImageTransport):
        async def generate_images(self, **kwargs: Any) -> list[GeneratedImage]:
            calls.append(1)
            raise PlaywrightError("No data found for resource with given identifier")

    client = FlowApiClient.__new__(FlowApiClient)
    client.profile_dir = Path("no-such-profile")
    client.transport = _LostBody()  # type: ignore[assignment]
    monkeypatch.setattr(client, "_mint_recaptcha_token", AsyncMock())

    with pytest.raises(PlaywrightError):
        await client._drive_images_generation(  # noqa: SLF001
            project_id=PROJECT, req=_request(), recaptcha_action="imageGeneration"
        )
    assert len(calls) == 1


@pytest.mark.parametrize(
    "exc",
    [
        NetworkError("bearer: HTTP 503 server error"),
        PwTimeout("Timeout 30000ms exceeded"),
        PwError("net::ERR_CONNECTION_RESET"),
        # What the HTTP transports raise on a hung submit (bearer.py, sapisidhash.py,
        # evaluate_fetch.py): exit 9 / retry would invite the double spend (#1279 review).
        TransportTimeoutError(detail="POST batchGenerateImages timed out after 60s"),
    ],
    ids=["5xx", "timeout", "reset", "transport-timeout"],
)
async def test_client_sends_an_http_image_submit_once_and_asks_to_reconcile(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    """#1275: the HTTP transports send the client's single-use reCAPTCHA token, and a 5xx,
    timeout or reset can come after Flow took the job. A resend is refused for the spent
    token or spends the daily image quota twice, so the submit goes out once."""
    calls: list[str] = []

    class _Failing(_HttpImageTransport):
        async def generate_images(self, **kwargs: Any) -> list[GeneratedImage]:
            calls.append(kwargs["request"].recaptcha_token)
            raise exc

    client = FlowApiClient.__new__(FlowApiClient)
    client.profile_dir = Path("no-such-profile")
    client.transport = _Failing()  # type: ignore[assignment]
    monkeypatch.setattr(client, "_mint_recaptcha_token", AsyncMock(return_value="minted"))

    with pytest.raises(NetworkError) as caught:
        await client._drive_images_generation(  # noqa: SLF001
            project_id=PROJECT, req=_request(), recaptcha_action="imageGeneration"
        )
    assert calls == ["minted"]
    exit_code = next(c for cls, c in EXIT_CODE_MAP.items() if isinstance(caught.value, cls))
    assert exit_code == 6
    assert caught.value.charged == "maybe"
    assert caught.value.next_action == "reconcile"
    assert caught.value.retryable is False
    hint = caught.value.to_problem_details()["remediation_hint"]
    assert "check the project in flow" in hint.lower()


async def test_migrated_image_route_dispatches_before_the_labs_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "auto")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"

    async def goto(url: str, **_: Any) -> None:
        page.url = url

    page.goto = goto
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001
    generated = [
        GeneratedImage(
            media_name=MEDIA,
            workflow_id=WORKFLOW,
            seed=1,
            prompt="a blue cup",
            model_name_type=Model.NARWHAL.value,
            aspect_ratio=Aspect.PORTRAIT.value,
            fife_url=URL,
            dimensions=(768, 1376),
        )
    ]
    run_images = AsyncMock(return_value=generated)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_composer.run_images", run_images)

    result = await transport.generate_images(project_id=PROJECT, request=_request())

    assert result == generated
    run_images.assert_awaited_once()
    assert page.url == "about:blank"


async def test_the_migrated_image_route_hands_the_refresh_resolver_to_the_composer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#546: without the resolver, a renamed image in the project fails on this host (exit
    32) where the labs driver heals it from the project listing."""
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "auto")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"

    async def goto(url: str, **_: Any) -> None:
        page.url = url

    page.goto = goto
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001
    run_images = AsyncMock(return_value=[])
    monkeypatch.setattr("gflow_cli.api.transports.migrated_composer.run_images", run_images)

    def resolver(_media_id: str) -> str | None:
        return None

    await transport.generate_images(project_id=PROJECT, request=_request(), name_resolver=resolver)

    assert run_images.await_args.kwargs["name_resolver"] is resolver


def test_ui_transport_owns_its_image_recaptcha_on_about_blank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#891: the answer no longer depends on the page. The URL-derived version read the
    parked ``about:blank`` as a labs account, and the client minted there -- turning
    exit 36 into a RecaptchaError. The UI transport never reads a client token."""
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport

    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = "about:blank"
    transport._page = page  # noqa: SLF001

    assert transport.uses_page_owned_image_recaptcha()


async def test_image_kill_switch_refuses_a_migrated_page_with_exit_36(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#891: with the client mint gone for the UI transport, this route guard is the only
    thing that keeps `GFLOW_CLI_FLOW_HOST=labs.google` an exit 36 for images."""
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings
    from gflow_cli.errors import FlowHostMigratedError

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001

    with structlog.testing.capture_logs() as logs, pytest.raises(FlowHostMigratedError):
        await transport.generate_images(project_id=PROJECT, request=_request())
    assert {"at": "image_flow_host_kill_switch"}.items() <= next(
        e for e in logs if e.get("event") == "ui_driver.migrated_host_bail"
    ).items()


async def test_image_batch_is_refused_on_the_migrated_host_before_any_submit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`generate_images_batch` drives labs selectors only. Without this guard it ran
    them against flow.google.com and died as UiSelectorDriftError (exit 23) — telling
    the user to file a frontend-drift bug about a frontend that was working. The
    single-image path had a guard from the start; the batch path had none, and the
    parity gate could not see it because both are behind the same leaf command.
    """
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings
    from gflow_cli.errors import FlowHostMigratedError

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "auto")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001

    with pytest.raises(FlowHostMigratedError):
        await transport.generate_images_batch(prompts=[_request()], jitter_range=(0.0, 0.0))


async def test_a_failed_migrated_image_run_defers_its_park_for_the_incident_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#792, image half: the park sat in a bare ``finally``, so a failed image run
    navigated to about:blank before ``FlowApiClient._capture_incident`` read the
    page and the bundle shipped an empty DOM. The park is deferred to the client's
    failure boundary; the routing/latch invariant above is unchanged."""
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "auto")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"

    async def goto(url: str, **_: Any) -> None:
        page.url = url

    page.goto = goto
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_composer.run_images",
        AsyncMock(side_effect=WireFormatError(detail="maseQ answered 200 without a media id")),
    )

    with pytest.raises(WireFormatError):
        await transport.generate_images(project_id=PROJECT, request=_request())

    assert page.url != "about:blank", "evidence destroyed before the bundle was staged"
    assert transport._deferred_park_pending is True  # noqa: SLF001

    await transport.park_deferred_page()
    assert page.url == "about:blank"
    assert transport._deferred_park_pending is False  # noqa: SLF001


async def test_a_cancelled_migrated_image_run_still_parks_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#792: the BaseException arm is the only one still parking inline — nothing
    stages a bundle for a cancel, so nothing is waiting on the page. It latches too,
    because a re-delivered cancel can pre-empt the park at its own `await`."""
    import asyncio

    from gflow_cli.api.transports.ui_automation import UiAutomationTransport
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "auto")
    reset_settings()
    transport = UiAutomationTransport()
    page = MagicMock()
    page.url = f"https://flow.google.com/project/{PROJECT}"

    async def goto(url: str, **_: Any) -> None:
        page.url = url

    page.goto = goto
    transport._page = page  # noqa: SLF001
    transport._setup_done = True  # noqa: SLF001
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_composer.run_images",
        AsyncMock(side_effect=asyncio.CancelledError),
    )

    with pytest.raises(asyncio.CancelledError):
        await transport.generate_images(project_id=PROJECT, request=_request())

    assert page.url == "about:blank"
    assert transport._deferred_park_pending is True  # noqa: SLF001


def test_a_character_image_request_keeps_the_labs_driver_on_a_labs_page() -> None:
    """Characters are driven on flow.google.com only when Flow SERVED it (#723): a page
    served labs keeps the labs driver, which attaches them by entity id."""
    from gflow_cli.api.transports.migrated_composer import migrated_images_prefer

    assert migrated_images_prefer(_request(), page_url="about:blank", project_id=PROJECT)
    assert not migrated_images_prefer(
        _request(reference_entities=("entity-1",)), page_url="about:blank", project_id=PROJECT
    )
    assert not migrated_images_prefer(
        _request(reference_entity_names=("Hero",)), page_url="about:blank", project_id=PROJECT
    )


async def test_run_images_attaches_characters_then_appends_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#723: settings, then the character chips, then the prompt AFTER them; the
    committed entity id is handed to the submit guard as the exact character set."""
    from gflow_cli.api.transports import migrated_composer as mc

    calls: list[str] = []
    composer = MagicMock()
    composer.ensure_editor = AsyncMock(side_effect=lambda *a, **k: calls.append("editor"))
    composer.ensure_editor_for = composer.ensure_editor
    composer.apply_image_settings = AsyncMock(side_effect=lambda *a, **k: calls.append("settings"))

    async def attach(*_: Any, **kw: Any) -> tuple[str, ...]:
        calls.append(f"attach:{kw['names']}:{kw['clear']}")
        return ("ent-sussy",)

    composer.attach_character_entities = attach
    composer.send_prompt = AsyncMock(side_effect=lambda *a, **k: calls.append("prompt"))
    composer.submit_images_and_observe = AsyncMock(return_value=[])
    monkeypatch.setattr(mc, "MigratedComposer", lambda **_: composer)

    request = _request(prompt="Sussy cooking", reference_entity_names=("Sussy",))
    await mc.run_images(MagicMock(url="about:blank"), request, project_id=PROJECT)

    assert calls == ["editor", "settings", "attach:('Sussy',):True", "prompt"]
    assert composer.send_prompt.await_args.kwargs["append"] is True
    kwargs = composer.submit_images_and_observe.await_args.kwargs
    assert kwargs["reference_ids"] == ()
    assert kwargs["entity_ids"] == ("ent-sussy",)


def test_a_submit_carrying_a_reference_nobody_asked_for_is_refused() -> None:
    """#723, measured live: a media chip deleted from the prompt with Backspace still rode
    the submit's media slot, and the old guard — which only checked that the expected ids
    were present — let five references through on a run that asked for one."""
    from gflow_cli.api.transports.migrated_composer import _image_body_problem

    leaked = submit_body(media=(MEDIA,), entities=("ent-sussy",))
    problem = _image_body_problem(leaked, (), None, ("ent-sussy",))
    assert problem is not None and MEDIA in problem

    exact = submit_body(media=(REFERENCE,), entities=("ent-sussy",))
    assert _image_body_problem(exact, (REFERENCE,), None, ("ent-sussy",)) is None
    # A lost character is refused too, and so is an extra one.
    assert _image_body_problem(submit_body(media=(REFERENCE,)), (REFERENCE,), None, ("e",))
    assert _image_body_problem(submit_body(entities=("e", "x")), (), None, ("e",))


def test_a_reference_named_only_in_the_prompt_is_missing_from_the_submit() -> None:
    """Review of #979: the substring check passes an uploaded id that survives only in the
    prompt document; the parsed media slot is what decides, and the id is named."""
    from gflow_cli.api.transports.migrated_composer import _image_body_problem

    body = submit_body(mentioned=(REFERENCE,), entities=("ent-sussy",))
    assert REFERENCE in body
    problem = _image_body_problem(body, (REFERENCE,), None, ("ent-sussy",))
    assert problem is not None and f"missing: {REFERENCE}" in problem


def test_an_unreadable_body_is_refused_only_when_references_are_expected() -> None:
    from gflow_cli.api.transports.migrated_composer import _image_body_problem

    assert _image_body_problem("ogiZ0b something else", ()) is None
    problem = _image_body_problem(f"ogiZ0b {REFERENCE}", (REFERENCE,))
    assert problem is not None and "could not be read" in problem


def _i2i_request(tmp_path: Path) -> Any:
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"x")
    return _request(prompt="x", ref_paths=(ref,))


@pytest.mark.asyncio
async def test_references_reload_past_an_intermittent_agent_only_composer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An account normally on the classic composer is sometimes served the agent-only one,
    which takes no references: a reload is free, so it comes before refusing."""
    import gflow_cli.api.transports.migrated_composer as mc
    from gflow_cli.api.transports import _mc_editor_gate

    monkeypatch.setattr(_mc_editor_gate, "AGENT_ONLY_RELOAD_WAIT_S", 0)
    editor = AsyncMock(side_effect=["agent_only", "agent_only", "classic"])
    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", editor)
    # Past the composer choice is the classic path, which is covered elsewhere.
    monkeypatch.setattr(
        mc.MigratedComposer,
        "apply_image_settings",
        AsyncMock(side_effect=RuntimeError("reached classic path")),
    )
    page = MagicMock(url="https://flow.google.com/project/p1", reload=AsyncMock())
    with pytest.raises(RuntimeError, match="reached classic path"):
        await mc.run_images(page, _i2i_request(tmp_path), project_id="p1")
    assert page.reload.await_count == 2


@pytest.mark.asyncio
async def test_references_are_refused_when_the_agent_only_composer_stays(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import gflow_cli.api.transports.migrated_composer as mc
    from gflow_cli.api.transports import _mc_editor_gate

    monkeypatch.setattr(_mc_editor_gate, "AGENT_ONLY_RELOAD_WAIT_S", 0)
    monkeypatch.setattr(mc.MigratedComposer, "ensure_editor", AsyncMock(return_value="agent_only"))
    page = MagicMock(url="https://flow.google.com/project/p1", reload=AsyncMock())
    with pytest.raises(FlowHostMigratedError):
        await mc.run_images(page, _i2i_request(tmp_path), project_id="p1")
    assert page.reload.await_count == mc.AGENT_ONLY_RELOADS
