"""Unit tests for the `--json` payload builders (pure, no I/O)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from gflow_cli import json_output
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.video import (
    Aspect,
    GenerateVideoRequest,
    Mode,
    VideoModel,
    VideoResult,
    VideoStatus,
)
from gflow_cli.errors import (
    ContentPolicyError,
    FlowAgentUiError,
    FlowAppError,
    WafRejectionError,
)


def _img(media_name: str = "img-1") -> GeneratedImage:
    return GeneratedImage(
        media_name=media_name,
        workflow_id="wf-1",
        seed=42,
        prompt="a cat",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://flow/x?Signature=abc",
        dimensions=(768, 1344),
    )


class TestImageResult:
    def test_complete_shape(self) -> None:
        payload = json_output.image_result(
            command="image t2i",
            project_id="proj-1",
            model="NARWHAL",
            images=[_img("a"), _img("b")],
            saved_paths=[Path("out/a.png"), Path("out/b.png")],
        )
        assert payload["status"] == "ok"
        assert payload["command"] == "image t2i"
        assert payload["project_id"] == "proj-1"
        assert payload["count"] == 2
        assert "ref_count" not in payload  # t2i omits it
        # Every GeneratedImage field must be surfaced — nothing dropped.
        assert payload["images"][0] == {
            "media_name": "a",
            "workflow_id": "wf-1",
            "seed": 42,
            "prompt": "a cat",
            "model_name_type": "NARWHAL",
            "aspect_ratio": "IMAGE_ASPECT_RATIO_PORTRAIT",
            "dimensions": {"width": 768, "height": 1344},
            "fife_url": "https://flow/x?Signature=abc",
            "is_signed_url": True,
            "local_path": str(Path("out/a.png")),
        }

    def test_i2i_includes_ref_count(self) -> None:
        payload = json_output.image_result(
            command="image i2i",
            project_id="proj-1",
            model="IMAGEN_3_5",
            images=[_img()],
            saved_paths=[Path("out/a.png")],
            ref_count=3,
        )
        assert payload["ref_count"] == 3

    @pytest.mark.parametrize(
        ("requested", "warnings"),
        [(1, None), (4, [{"type": "images_missing", "requested": 4, "returned": 1}])],
    )
    def test_warns_only_when_images_are_missing(
        self, requested: int, warnings: list[dict[str, object]] | None
    ) -> None:
        payload = json_output.image_result(
            command="image t2i",
            project_id="proj-1",
            model="NARWHAL",
            images=[_img()],
            saved_paths=[Path("out/a.png")],
            requested=requested,
        )
        assert payload.get("warnings") == warnings
        assert payload["count"] == 1


class TestVideoResult:
    def _req(self) -> GenerateVideoRequest:
        return GenerateVideoRequest(
            prompt="move",
            mode=Mode.I2V,
            aspect=Aspect.PORTRAIT,
            # omni-flash, not a Veo model: it is the only model that renders a
            # duration control, so it is the only one a duration is valid with
            # (refs #451/#288). The JSON shape under test is model-agnostic.
            model=VideoModel.OMNI_FLASH,
            duration=8,
            count=1,
            start_image=Path("hero.png"),
        )

    def test_success_shape(self, tmp_path: Path) -> None:
        out = tmp_path / "v.mp4"
        result = VideoResult(
            status=VideoStatus(media_id="m-1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=out,
        )
        payload = json_output.video_result(command="video i2v", request=self._req(), result=result)
        assert payload["status"] == "ok"
        assert payload["succeeded"] is True
        assert payload["media_id"] == "m-1"
        assert payload["local_path"] == str(out)
        assert payload["request"]["model"] == "omni_flash"
        assert payload["request"]["mode"] == "i2v"
        assert payload["request"]["duration"] == 8

    def test_json_reports_resolved_duration_resolution(self) -> None:
        """A bare t2v reports the model, duration and resolution of the request that ran."""
        bare = GenerateVideoRequest(prompt="boat", aspect=Aspect.PORTRAIT)
        sent = GenerateVideoRequest(
            prompt="boat",
            aspect=Aspect.PORTRAIT,
            model=VideoModel.OMNI_1_2_FLASH,
            duration=4,
            resolution="360p",
        )
        result = VideoResult(
            status=VideoStatus(media_id="m-3", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=None,
            sent_request=sent,
        )
        payload = json_output.video_result(command="video t2v", request=bare, result=result)
        request = payload["request"]
        assert (request["model"], request["duration"], request["resolution"]) == (
            "omni_1_2_flash",
            4,
            "360p",
        )

    def test_failure_shape(self) -> None:
        result = VideoResult(
            status=VideoStatus(
                media_id="m-2",
                status="MEDIA_GENERATION_STATUS_FAILED",
                failure_reasons=("policy",),
                error_message="blocked",
            ),
            local_path=None,
        )
        payload = json_output.video_result(command="video t2v", request=self._req(), result=result)
        assert payload["status"] == "fail"
        assert payload["succeeded"] is False
        assert payload["local_path"] is None
        assert payload["failure_reasons"] == ["policy"]
        assert payload["error_message"] == "blocked"

    def test_model_none_serializes_as_null(self) -> None:
        req = GenerateVideoRequest(prompt="x", mode=Mode.T2V)  # model None -> Flow UI default
        result = VideoResult(
            status=VideoStatus(media_id="m", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=Path("v.mp4"),
        )
        payload = json_output.video_result(command="video t2v", request=req, result=result)
        assert payload["request"]["model"] is None


def test_json_output_carries_route_visibility_retried(tmp_path: Path) -> None:
    """Row 30: the image and video results say which path ran, at which visibility, and
    whether a refused submit was retried; a UI result says ``ui``."""
    direct = replace(_img(), transport="direct_http", visibility="headless", retried=True)
    image = json_output.image_result(
        command="image t2i",
        project_id="proj-1",
        model="NARWHAL",
        images=[direct],
        saved_paths=[Path("out/a.png")],
    )
    assert (image["route"], image["visibility"], image["retried"]) == ("direct", "headless", True)

    clip = VideoResult(
        status=VideoStatus(media_id="m-1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=tmp_path / "v.mp4",
        transport="direct_http",
        visibility="headless",
        retried=True,
    )
    req = GenerateVideoRequest(prompt="x", mode=Mode.T2V)
    video = json_output.video_result(command="video t2v", request=req, result=clip)
    assert (video["route"], video["visibility"], video["retried"]) == ("direct", "headless", True)

    ui = VideoResult(
        status=VideoStatus(media_id="m-2", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=None,
        visibility="headed",
    )
    ui_video = json_output.video_result(command="video t2v", request=req, result=ui)
    assert (ui_video["route"], ui_video["visibility"], ui_video["retried"]) == (
        "ui",
        "headed",
        False,
    )


class TestErrorPayload:
    def test_retryable_waf(self) -> None:
        payload = json_output.error_payload(WafRejectionError("blocked"))
        assert payload["status"] == "fail"
        assert payload["error"]["class"] == "WafRejectionError"
        assert payload["error"]["retryable"] is True
        assert payload["error"]["exit_code"] == 10
        assert payload["error"]["title"]  # RFC 9457 fields carried through

    def test_terminal_content_policy_not_retryable(self) -> None:
        payload = json_output.error_payload(ContentPolicyError("nope"))
        assert payload["error"]["class"] == "ContentPolicyError"
        assert payload["error"]["retryable"] is False
        assert payload["error"]["exit_code"] == 5
        assert "remediation_hint" in payload["error"]
        assert payload["error"]["remediation_hint"] == ContentPolicyError("nope").remediation_hint

    def test_flow_app_and_agent_ui_errors_retryable(self) -> None:
        """§6.5 retryable-contract correction (S24): both cohort/crash errors are
        documented retryable and the JSON surface must agree."""
        app = json_output.error_payload(FlowAppError("Flow web app crashed"))
        assert app["error"]["retryable"] is True
        assert app["error"]["exit_code"] == 31
        agent = json_output.error_payload(FlowAgentUiError("agentic cohort"))
        assert agent["error"]["retryable"] is True
        assert agent["error"]["exit_code"] == 25

    def test_retryable_derives_from_shared_classification(self) -> None:
        """CLI JSON must key off errors.is_retryable — no private drift list (S24)."""
        from gflow_cli.errors import is_retryable

        for exc in (
            FlowAppError("x"),
            FlowAgentUiError("x"),
            WafRejectionError("x"),
            ContentPolicyError("x"),
        ):
            assert json_output.error_payload(exc)["error"]["retryable"] is is_retryable(exc)

    def test_local_cli_json_includes_path_and_artifacts(self) -> None:
        """S21 (local half): the CLI --json error carries the full local
        incident object so the operator can find the bundle."""
        from gflow_cli.diagnostics import IncidentRef

        exc = FlowAppError("crash")
        exc.incident_ref = IncidentRef(
            id="corr-fp",
            capture_status="partial",
            path=Path("C:/somewhere/incidents/x"),
            artifacts=("ui.json",),
        )
        incident = json_output.error_payload(exc)["error"]["incident"]
        assert incident == {
            "id": "corr-fp",
            "capture_status": "partial",
            "path": str(Path("C:/somewhere/incidents/x")),
            "artifacts": ["ui.json"],
        }

    def test_error_payload_without_ref_has_no_incident_key(self) -> None:
        assert "incident" not in json_output.error_payload(FlowAppError("x"))["error"]

    def test_unexpected_is_privacy_safe_by_default(self) -> None:
        payload = json_output.unexpected_payload()
        assert payload["error"]["class"] == "UnexpectedError"
        assert payload["error"]["retryable"] is False
        assert payload["error"]["exit_code"] == 1
        # The raw exception message/stack must never leak into the payload
        # unless the caller explicitly opts in via debug=.
        assert "detail" not in payload["error"]
        assert "traceback" not in payload["error"]

    def test_unexpected_payload_surfaces_incident_ref(self) -> None:
        """Review fix: unexpected exceptions also get bundles — the JSON
        surface must point at them or the evidence is never found."""
        from gflow_cli.diagnostics import IncidentRef

        ref = IncidentRef(
            id="corr-fp",
            capture_status="partial",
            path=Path("C:/somewhere/incidents/x"),
            artifacts=("network.json",),
        )
        payload = json_output.unexpected_payload(incident_ref=ref)
        assert payload["error"]["incident"]["id"] == "corr-fp"
        assert payload["error"]["incident"]["path"] == str(Path("C:/somewhere/incidents/x"))
        assert "incident" not in json_output.unexpected_payload()["error"]

    def test_unexpected_with_debug_includes_detail_and_traceback(self) -> None:
        try:
            raise ValueError("boom")
        except ValueError as exc:
            payload = json_output.unexpected_payload(debug=exc)
        assert payload["error"]["detail"] == "boom"
        assert "ValueError" in payload["error"]["traceback"]
        assert "boom" in payload["error"]["traceback"]
        # Non-debug fields stay identical to the default shape.
        assert payload["error"]["class"] == "UnexpectedError"
        assert payload["error"]["exit_code"] == 1

    def test_unexpected_payload_respects_charged_override_1968(self) -> None:
        default_err = json_output.unexpected_payload()["error"]
        assert default_err["charged"] == "maybe"
        assert default_err["next_action"] == "none"
        assert default_err["retryable"] is False
        assert default_err["exit_code"] == 1

        uncharged_err = json_output.unexpected_payload(charged="no")["error"]
        assert uncharged_err["charged"] == "no"
        assert uncharged_err["next_action"] == "none"
        assert uncharged_err["retryable"] is False
        assert uncharged_err["exit_code"] == 1

    def test_unexpected_payload_reports_class_and_fingerprint_without_message_2279(self) -> None:
        from gflow_cli.telemetry import crash_key

        token = "ya29.secret_json_payload_token"
        signed = "https://storage.googleapis.com/b/f.mp4?Signature=SecretSig&Expires=9999999999"
        try:
            raise KeyError(f"{token} {signed}")
        except KeyError as exc:
            expected_fp = crash_key(exc)
            payload = json_output.unexpected_payload(exc=exc)

        err = payload["error"]
        assert err["class"] == "UnexpectedError"
        assert err["exception_class"] == "KeyError"
        assert err["fingerprint"] == expected_fp
        assert "gflow feedback" not in err["remediation"]  # no bundle to draft from
        assert "gflow-cli/issues" in err["remediation"]
        assert "detail" not in err
        assert "traceback" not in err
        serialized = json_output.dumps(payload)
        assert token not in serialized
        assert signed not in serialized
        assert "SecretSig" not in serialized

    def test_unexpected_payload_survives_broken_crash_key_2279(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli import telemetry

        monkeypatch.setattr(
            telemetry, "crash_key", lambda _: (_ for _ in ()).throw(RuntimeError("broken"))
        )
        payload = json_output.unexpected_payload(exc=ValueError("secret_tok"))
        err = payload["error"]
        assert err["class"] == "UnexpectedError"
        assert err["exception_class"] == "ValueError"
        assert "fingerprint" not in err
        assert "secret_tok" not in json_output.dumps(payload)
