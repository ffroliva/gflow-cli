"""Click-runner tests for `gflow image upload` and `gflow image t2i`."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog
from click.testing import CliRunner

from gflow_cli.api.dto import AssetInfo, GeneratedImage
from tests.cli.fakes import _make_generated_image, _make_t2i_client


class FakeRecorder:
    def __init__(self) -> None:
        self.uploads: list[dict] = []
        self.generated: list[dict] = []
        self.closed = False
        # media_names the guard should treat as already-recorded (#281 tests).
        self.recorded_media_ids: set[str] = set()
        # #772 looks a local --ref up in the catalog: an empty one records no upload.
        self.repository = MagicMock()
        self.repository.resolve_seed_image_by_file.return_value = None

    def close(self) -> None:
        self.closed = True

    def record_upload_image(self, **kwargs: object) -> None:
        self.uploads.append(kwargs)

    def record_generated_images(self, **kwargs: object) -> None:
        self.generated.append(kwargs)

    def is_media_recorded(self, *, profile_name: str, flow_media_id: str) -> bool:
        return flow_media_id in self.recorded_media_ids

    def verify_media_attribution(
        self, *, profile_name: str, images: Sequence[GeneratedImage]
    ) -> None:
        """Mirrors ``OperationRecorder.verify_media_attribution`` (issue #283)
        so CLI-wiring tests exercise the same already-recorded/raise contract
        without a real ``DataStore``."""
        from gflow_cli.errors import MediaAttributionError

        already_recorded = [
            img.media_name
            for img in images
            if self.is_media_recorded(profile_name=profile_name, flow_media_id=img.media_name)
        ]
        if already_recorded:
            msg = (
                "the driver returned media that already exists in local history — "
                "wrong-media attribution (#281); nothing was downloaded: "
                f"{', '.join(already_recorded)}"
            )
            raise MediaAttributionError(msg)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _make_mock_client(*, asset_name: str = "asset-uuid-123") -> MagicMock:
    """Stub FlowApiClient: create_project + upload_image succeed."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.create_project = AsyncMock(
        return_value=MagicMock(project_id="proj-1", title="gflow-cli upload")
    )
    client.upload_image = AsyncMock(
        return_value=AssetInfo(
            name=asset_name,
            project_id="proj-1",
            workflow_id="wf-1",
            display_name="hero.png",
            width=1024,
            height=1536,
        )
    )
    # labs: no in-place upload, so the command keeps the REST upload (#1200)
    client.upload_reference_in_place = AsyncMock(return_value=None)
    return client


# A 1x1 PNG header: magic bytes + IHDR, enough for the local check and the dimensions read.
_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
_PROJECT = "0f4bd0a5-1c2e-4d55-9b8a-6a3f1e2d4c7b"
_MEDIA = "f9efcc22-495d-4c89-9b9b-f9dce015742b"


def _migrated_client() -> MagicMock:
    """flow.google.com: the in-place (``maseQ``) upload answers with the media id."""
    from gflow_cli.api.image import ImageRef

    client = _make_mock_client()
    client.upload_reference_in_place = AsyncMock(
        return_value=ImageRef(name=_MEDIA, display_name="hero-1a2b3c4d.png", in_project=True)
    )
    return client


def _invoke_upload(runner: CliRunner, tmp_path: Path, client: MagicMock, *args: str) -> object:
    from gflow_cli.cli import main

    with (
        patch("gflow_cli.cli_image_upload.FlowApiClient", return_value=client),
        patch("gflow_cli.cli_image_upload._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_image_upload._resolve_profile", return_value="default"),
    ):
        return runner.invoke(main, ["image", "upload", *args])


class TestImageUploadMigrated:
    """#1200: ``image upload`` on flow.google.com, through the in-place upload."""

    def test_json_names_the_media_id_mime_and_bytes_in_the_given_project(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        import json

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        result = _invoke_upload(runner, tmp_path, client, str(png), "--project", _PROJECT, "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload == {
            "status": "ok",
            "media_id": _MEDIA,
            "mime": "image/png",
            "bytes": len(_PNG),
            "project_id": _PROJECT,
            "display_name": "hero-1a2b3c4d.png",
            "width": 1,
            "height": 1,
        }
        client.create_project.assert_not_called()  # --project: nothing new is created
        client.upload_reference_in_place.assert_awaited_once_with(_PROJECT, png)
        client.upload_image.assert_not_called()  # the labs REST route is never tried

    @pytest.mark.parametrize("unconfirmed", [True, False])
    def test_a_new_project_titled_by_flow_is_reported(
        self, runner: CliRunner, tmp_path: Path, unconfirmed: bool
    ) -> None:
        """#1804: ``--project`` omitted creates one; a title Flow did not keep is a warning."""
        import json

        from gflow_cli.api.dto import ProjectInfo

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        made = ProjectInfo(_PROJECT, "Flow default", title_unconfirmed=unconfirmed)
        client.create_project = AsyncMock(return_value=made)
        result = _invoke_upload(runner, tmp_path, client, str(png), "--json")
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload.get("warnings", []) == made.title_warnings()

    @pytest.mark.parametrize("as_json", [True, False])
    def test_an_upload_failing_after_the_create_still_reports_the_title(
        self, runner: CliRunner, tmp_path: Path, as_json: bool
    ) -> None:
        """#1820: the project exists even though the upload failed, so its title is reported."""
        from gflow_cli.api.dto import ProjectInfo
        from gflow_cli.api.image import describe_result_warning
        from gflow_cli.errors import MediaUploadRejectedError

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        made = ProjectInfo(_PROJECT, "Flow default", title_unconfirmed=True)
        client.create_project = AsyncMock(return_value=made)
        client.upload_reference_in_place = AsyncMock(
            side_effect=MediaUploadRejectedError("upload refused")
        )
        args = [str(png), *(["--json"] if as_json else [])]
        result = _invoke_upload(runner, tmp_path, client, *args)
        assert result.exit_code != 0, result.output
        if as_json:
            payload = json.loads(result.stdout)
            assert payload["error"]["warnings"] == made.title_warnings()
        else:
            line = describe_result_warning(made.title_warnings()[0])
            assert line in " ".join(result.output.split())

    def test_the_uploaded_id_round_trips_into_ref_in_the_same_project(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        """The recorded upload is what ``--ref <id>`` resolves in place (#933/#995)."""
        from gflow_cli.cli_image import _classify_ref, _enrich_uuid_refs

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        result = _invoke_upload(
            runner, tmp_path, _migrated_client(), str(png), "--project", _PROJECT
        )
        assert result.exit_code == 0, result.output

        ref = _classify_ref(_MEDIA)
        assert not isinstance(ref, Path)  # the id is taken as a media UUID, not a path
        [same] = _enrich_uuid_refs([ref], "default", project_id=_PROJECT)
        assert same.in_project is True
        assert same.display_name == "hero-1a2b3c4d.png"  # the caption the composer finds
        [other] = _enrich_uuid_refs([ref], "default", project_id=_MEDIA)
        assert other.in_project is False  # another project does not hold the image

    def test_a_file_that_is_not_an_image_exits_2_before_any_browser(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        key = tmp_path / "id_rsa.png"
        key.write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----")
        with patch("gflow_cli.cli_image_upload.FlowApiClient") as client_cls:
            from gflow_cli.cli import main

            result = runner.invoke(main, ["image", "upload", str(key)])
        assert result.exit_code == 2, result.output
        assert "Not a supported image format" in result.output
        client_cls.assert_not_called()

    def test_a_catalog_failure_keeps_stdout_one_json_document(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        import json

        from gflow_cli.errors import DataStoreError

        class _BrokenRecorder(FakeRecorder):
            def record_upload_image(self, **kwargs: object) -> None:
                raise DataStoreError(detail="database is locked")

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        with patch("gflow_cli.cli_image_upload.OperationRecorder.open") as open_:
            open_.return_value = _BrokenRecorder()
            result = _invoke_upload(
                runner, tmp_path, _migrated_client(), str(png), "--project", _PROJECT, "--json"
            )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["media_id"] == _MEDIA  # no console line before it

    def test_the_id_is_printed_even_when_closing_the_client_fails(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        client.__aexit__ = AsyncMock(side_effect=RuntimeError("browser close failed"))
        result = _invoke_upload(runner, tmp_path, client, str(png), "--project", _PROJECT)
        assert result.exit_code != 0  # the close failure is still reported
        assert _MEDIA in result.output  # but the stored upload's id was printed first

    def test_a_flow_rejection_exits_27(self, runner: CliRunner, tmp_path: Path) -> None:
        from gflow_cli.errors import MediaUploadRejectedError

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        client.upload_reference_in_place = AsyncMock(
            side_effect=MediaUploadRejectedError(detail="Flow refused the upload")
        )
        result = _invoke_upload(runner, tmp_path, client, str(png), "--project", _PROJECT)
        assert result.exit_code == 27, result.output

    @pytest.mark.parametrize("next_action", ["reconcile", "retry"])
    def test_json_keeps_the_raise_sites_next_action(
        self, runner: CliRunner, tmp_path: Path, next_action: str
    ) -> None:
        """#1914: a lost or unsent upload is not the file's fault; --json must not reset it."""
        from gflow_cli.errors import MediaUploadRejectedError

        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _migrated_client()
        client.upload_reference_in_place = AsyncMock(
            side_effect=MediaUploadRejectedError(detail="no reply", next_action=next_action)
        )
        result = _invoke_upload(runner, tmp_path, client, str(png), "--project", _PROJECT, "--json")
        assert result.exit_code == 27, result.output
        error = json.loads(result.stdout)["error"]
        assert (error["next_action"], error["retryable"], error["charged"]) == (
            next_action,
            next_action == "retry",
            "no",
        )


class TestImageUpload:
    def test_image_upload_prints_uuid(self, runner: CliRunner, tmp_path: Path) -> None:
        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)  # placeholder bytes; client is mocked
        client = _make_mock_client(asset_name="asset-uuid-123")

        with (
            patch("gflow_cli.cli_image_upload.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image_upload._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image_upload._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "upload", str(png)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        # Lock the wire contract: project must be titled "gflow-cli upload" so
        # uploads don't pollute the user's library with untitled drafts.
        client.create_project.assert_awaited_once_with(title="gflow-cli upload")
        client.upload_image.assert_awaited_once()
        # The UUID must be visible in stdout (primary user-facing value).
        assert "asset-uuid-123" in result.output
        # Dimensions ought to surface for human consumption.
        assert "1024" in result.output and "1536" in result.output

    def test_image_upload_uses_default_profile(self, runner: CliRunner, tmp_path: Path) -> None:
        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _make_mock_client()

        # _resolve_profile is the single chokepoint — assert it's invoked with None
        # when --profile is omitted, which is what "uses default" means in this CLI.
        with (
            patch("gflow_cli.cli_image_upload.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image_upload._make_provider_dir", return_value=tmp_path / "prof"),
            patch(
                "gflow_cli.cli_image_upload._resolve_profile", return_value="default"
            ) as resolve_mock,
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "upload", str(png)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        resolve_mock.assert_called_once_with(None)

    def test_image_upload_errors_on_missing_file(self, runner: CliRunner, tmp_path: Path) -> None:
        missing = tmp_path / "does_not_exist.png"
        # No mocks needed — Click's `exists=True` should reject before any I/O.
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "upload", str(missing)],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output
        # Click writes a friendly error mentioning the offending path.
        assert str(missing) in result.output or "does not exist" in result.output.lower()


class TestI2iRefCap:
    def test_i2i_rejects_over_cap_refs(self, runner: CliRunner) -> None:
        # imagen4 caps at 3 refs; 4 UUID refs must be rejected at the CLI
        # boundary (exit 2) before any profile/network work. UUIDs are used so
        # _classify_ref treats them as assets and doesn't stat a local file.
        uuids = [
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
            "33333333-3333-3333-3333-333333333333",
            "44444444-4444-4444-4444-444444444444",
        ]
        from gflow_cli.cli import main

        args = ["image", "i2i", "stylize", "--model", "imagen4"]
        for u in uuids:
            args += ["--ref", u]
        result = runner.invoke(main, args, catch_exceptions=False)

        assert result.exit_code == 2, result.output
        assert "at most 3" in result.output


# ---------------------------------------------------------------------------
# t2i subcommand
# ---------------------------------------------------------------------------


class TestImageT2I:
    def test_unknown_migrated_character_returns_reference_not_found(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        from gflow_cli.cli import main

        client = _make_t2i_client()
        characters = [{"entityId": "another", "entityInfo": {"displayName": "CatalogOnly"}}]
        client.list_characters = AsyncMock(return_value=characters)
        client._list_characters = AsyncMock(return_value=(characters, "batchexecute:Zzl0ze"))
        out_dir = tmp_path / "out"
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(
                main,
                [
                    "image",
                    "t2i",
                    "@Missing cooks",
                    "--project",
                    "proj-1",
                    "--out",
                    str(out_dir),
                    "--json",
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 32, result.output
        error = json.loads(result.stdout)["error"]
        assert error["type"].endswith("/reference-not-found")
        assert error["exit_code"] == 32
        assert error["charged"] == "no" and error["retryable"] is False
        assert error["next_action"] == "fix_input"
        assert "@Missing" in error["detail"] and "CatalogOnly" not in error["detail"]
        assert "gflow character list --project <id>" in error["remediation_hint"]
        client.generate_image.assert_not_called()
        client.generate_images_batch.assert_not_called()

    def test_t2i_single_image_writes_one_file(self, runner: CliRunner, tmp_path: Path) -> None:
        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.generate_image.assert_awaited_once()
        client.generate_images_batch.assert_not_called()
        # download_image called once for the single image
        assert client.download_image.await_count == 1
        # File should be at out_dir/m1_1.png (no date subdir when --out passed explicitly)
        written = list(out_dir.rglob("*.png"))
        assert len(written) == 1, written

    def test_t2i_multi_image_writes_n_files(self, runner: CliRunner, tmp_path: Path) -> None:
        images = [
            _make_generated_image(media_name="m1", seed=1),
            _make_generated_image(media_name="m2", seed=2),
            _make_generated_image(media_name="m3", seed=3),
        ]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "-n", "3", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.generate_images_batch.assert_awaited_once()
        client.generate_image.assert_not_called()
        assert client.download_image.await_count == 3
        written = sorted(p.name for p in out_dir.rglob("*.png"))
        assert written == ["m1_1.png", "m2_2.png", "m3_3.png"], written

    def test_t2i_invalid_aspect_errors(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "t2i", "a cat", "--aspect", "5:7"],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output

    @pytest.mark.parametrize(
        ("ratio", "expected_wire"),
        [
            ("4:5", "IMAGE_ASPECT_RATIO_PORTRAIT_FOUR_FIVE"),
            ("21:9", "IMAGE_ASPECT_RATIO_LANDSCAPE_TWENTY_ONE_NINE"),
        ],
    )
    def test_t2i_accepts_additional_dropdown_aspects(
        self, runner: CliRunner, tmp_path: Path, ratio: str, expected_wire: str
    ) -> None:
        from gflow_cli.cli import main

        client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--aspect", ratio, "--out", str(tmp_path / "out")],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        req = client.generate_image.await_args.kwargs["req"]
        assert req.aspect.value == expected_wire

    @pytest.mark.parametrize("count", ["0", "5"])
    def test_t2i_invalid_count_errors(self, runner: CliRunner, count: str) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "t2i", "a cat", "-n", count],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output

    def test_t2i_passes_model_correctly(self, runner: CliRunner, tmp_path: Path) -> None:
        images = [_make_generated_image(media_name="m1", model="HARBOR_SEAL")]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "t2i",
                    "a cat",
                    "--model",
                    "nano2-lite",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        # Inspect the GenerateImageRequest passed to generate_image.
        from gflow_cli.api.image import Model

        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        assert req.model == Model.HARBOR_SEAL
        assert req.model.value == "HARBOR_SEAL"


# ---------------------------------------------------------------------------
# i2i subcommand
# ---------------------------------------------------------------------------


def _make_i2i_client(
    *,
    images: list[GeneratedImage] | None = None,
    upload_uuid: str = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2",
) -> MagicMock:
    """Stub FlowApiClient: create_project + upload_image + generate_image[s_batch]."""
    images = images or [_make_generated_image()]
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.create_project = AsyncMock(
        return_value=MagicMock(project_id="proj-1", title="gflow-cli i2i")
    )
    client.upload_image = AsyncMock(
        return_value=AssetInfo(
            name=upload_uuid,
            project_id="proj-1",
            workflow_id="wf-1",
            display_name="hero.png",
            width=1024,
            height=1536,
        )
    )
    client.generate_image = AsyncMock(return_value=images[0])
    client.generate_images_batch = AsyncMock(return_value=images)
    # labs: no in-place upload, so a local --ref stays a path for the editor dialog (#772)
    client.upload_reference_in_place = AsyncMock(return_value=None)

    async def _fake_download(image: GeneratedImage, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        return out_path

    client.download_image = AsyncMock(side_effect=_fake_download)
    return client


class TestImageJsonOutput:
    def test_t2i_json_emits_clean_machine_readable_result(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        import json as _json

        client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
        out_dir = tmp_path / "out"
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--json", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        # Output must be pure JSON — progress chatter is suppressed under --json,
        # so json.loads succeeding is itself the assertion that nothing leaked.
        data = _json.loads(result.stdout)
        assert data["status"] == "ok"
        assert data["command"] == "image t2i"
        assert data["count"] == 1
        assert data["images"][0]["media_name"] == "m1"
        assert data["images"][0]["local_path"].endswith("m1_1.png")

    def test_t2i_json_rejects_multi_prompt(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "t2i", "first", "second", "--json"],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output
        assert "single-prompt" in result.output

    def test_i2i_json_includes_ref_count(self, runner: CliRunner, tmp_path: Path) -> None:
        import json as _json

        client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
        out_dir = tmp_path / "out"
        uuid = "11111111-1111-1111-1111-111111111111"
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "i2i", "stylize", "--ref", uuid, "--json", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        data = _json.loads(result.stdout)
        assert data["command"] == "image i2i"
        assert data["ref_count"] == 1
        assert data["images"][0]["media_name"] == "m1"

    @pytest.mark.parametrize(
        "args",
        [["t2i", "a cat"], ["i2i", "a cat", "--ref", "11111111-1111-1111-1111-111111111111"]],
    )
    def test_json_warns_when_images_are_missing(
        self, runner: CliRunner, tmp_path: Path, args: list[str]
    ) -> None:
        """#1489: one image for -n 2 exits 0 and says so."""
        import json as _json

        client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", *args, "-n", "2", "--json", "--out", str(tmp_path / "out")],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        warnings = _json.loads(result.stdout)["warnings"]  # stdout: logs go to stderr
        assert [w for w in warnings if w["type"] == "images_missing"] == [
            {"type": "images_missing", "requested": 2, "returned": 1}
        ]

    @pytest.mark.parametrize(
        "args",
        [["t2i", "a cat"], ["i2i", "a cat", "--ref", "11111111-1111-1111-1111-111111111111"]],
    )
    def test_json_warns_when_flow_kept_another_project_title(
        self, runner: CliRunner, tmp_path: Path, args: list[str]
    ) -> None:
        """#1784: the requested title did not stick; the run succeeds and says so."""
        import json as _json

        from gflow_cli.api.dto import ProjectInfo

        client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
        client.create_project.return_value = ProjectInfo(
            "proj-x", "Flow default", title_unconfirmed=True
        )
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", *args, "--json", "--out", str(tmp_path / "out")],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        warnings = _json.loads(result.stdout)["warnings"]
        unconfirmed = [w for w in warnings if w["type"] == "project_title_unconfirmed"]
        assert [(w["project_id"], w["saved_title"]) for w in unconfirmed] == [
            ("proj-x", "Flow default")
        ]


class TestImageI2I:
    def test_i2i_attaches_local_ref_paths(self, runner: CliRunner, tmp_path: Path) -> None:
        """Local --ref path lands on req.ref_paths for UI media-dialog attach —
        it must NOT hit the REST uploadImage endpoint (which 401s, see #15/#39)."""
        png = tmp_path / "hero.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        client = _make_i2i_client(upload_uuid="should-not-be-used")
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "i2i", "make it cinematic", "--ref", str(png), "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.upload_image.assert_not_called()
        # Local file goes to req.ref_paths (UI-attached); refs (wire UUIDs) stays empty.
        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        assert req.refs == ()
        assert len(req.ref_paths) == 1
        assert req.ref_paths[0] == png.resolve()

    def test_i2i_applies_tool_and_records_provenance(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`--tool` on i2i rewrites the prompt and threads original_prompt + tool
        onto the GenerateImageRequest for recording (PR2 broaden)."""
        from gflow_cli.tools.invocation import AppliedTool

        png = tmp_path / "hero.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        client = _make_i2i_client(upload_uuid="unused")
        out_dir = tmp_path / "out"
        sentinel = AppliedTool(
            name="creative-director", version="1", model="gemini-2.5-flash", config_hash="z" * 64
        )

        def fake_apply(text, tool_specs, *, category, quiet, **_):  # noqa: ANN001, ANN003, ANN202
            assert category == "image"
            return "EXPANDED CINEMATIC", text, sentinel

        # i2i tool expansion now flows through services.mentions.resolve_and_apply,
        # which imports apply_tool_option from its source module at call time.
        monkeypatch.setattr("gflow_cli._cli_helpers.apply_tool_option", fake_apply)

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "make it cinematic",
                    "--ref",
                    str(png),
                    "--tool",
                    "creative-director",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        req = client.generate_image.await_args.kwargs["req"]
        assert req.prompt == "EXPANDED CINEMATIC"
        assert req.original_prompt == "make it cinematic"
        assert req.tool is sentinel

    def test_i2i_passes_through_uuid_refs(self, runner: CliRunner, tmp_path: Path) -> None:
        """Bare-UUID --ref must NOT trigger upload_image and must be used verbatim."""
        uuid_str = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2"
        client = _make_i2i_client(upload_uuid="should-not-be-used")
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "i2i", "stylize this", "--ref", uuid_str, "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.upload_image.assert_not_called()
        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        assert len(req.refs) == 1
        assert req.refs[0].name == uuid_str

    def test_i2i_splits_paths_and_uuids(self, runner: CliRunner, tmp_path: Path) -> None:
        """Mixed `--ref path --ref uuid` → local path on ref_paths (UI-attached),
        bare UUID on refs (wire). No REST upload for either."""
        png = tmp_path / "hero.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        passthrough_uuid = "22222222-2222-2222-2222-222222222222"
        client = _make_i2i_client(upload_uuid="should-not-be-used")
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "blend",
                    "--ref",
                    str(png),
                    "--ref",
                    passthrough_uuid,
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.upload_image.assert_not_called()
        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        # Local path → ref_paths; bare UUID → refs.
        assert [p for p in req.ref_paths] == [png.resolve()]
        assert [r.name for r in req.refs] == [passthrough_uuid]

    def test_i2i_errors_on_no_refs(self, runner: CliRunner) -> None:
        """`image i2i` without any --ref must exit 2 with a clear message."""
        from gflow_cli.cli import main

        # No mocks — should fail Click validation BEFORE any I/O.
        result = runner.invoke(
            main,
            ["image", "i2i", "a cat"],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output
        # Click's "Missing option '--ref'" is acceptable; we also want users to
        # know t2i exists for text-only generation. The custom message lands in
        # the option's help text and (when raised by us) in stderr.
        lower = result.output.lower()
        assert "ref" in lower

    def test_i2i_errors_on_missing_ref_file(self, runner: CliRunner, tmp_path: Path) -> None:
        """`--ref nonexistent.png` (looks like a path, file missing) → exit 2."""
        missing = tmp_path / "does_not_exist.png"
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "i2i", "a cat", "--ref", str(missing)],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output
        lower = result.output.lower()
        assert "does not exist" in lower or "not found" in lower or str(missing) in result.output

    @pytest.mark.parametrize("kind", ["empty", "dot", "folder", "symlink-to-folder"])
    @pytest.mark.parametrize("command", ["i2i", "generate"])
    def test_ref_that_is_not_a_file_is_a_usage_error(
        self,
        runner: CliRunner,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        kind: str,
        command: str,
    ) -> None:
        """`--ref ""`, `.` or a folder exits 2 before a client opens, like a missing file.

        `Path("").resolve(strict=True)` is the current folder, so these passed the existence
        check and failed later reading the folder as an image (`IsADirectoryError`, exit 1).
        """
        folder = tmp_path / "refs"
        folder.mkdir()
        link = tmp_path / "refs-link"
        if sys.platform == "win32":  # a junction needs no privilege on Windows; a symlink does
            import _winapi

            _winapi.CreateJunction(str(folder), str(link))
        else:
            link.symlink_to(folder, target_is_directory=True)
        ref = {"empty": "", "dot": ".", "folder": str(folder), "symlink-to-folder": str(link)}[kind]
        monkeypatch.chdir(tmp_path)
        client = MagicMock()
        from gflow_cli.cli import main

        with (
            patch("gflow_cli.cli_image.FlowApiClient", client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(main, ["image", command, "a cat", "--ref", ref])

        assert result.exit_code == 2, result.output
        assert "is not a file" in result.output
        client.assert_not_called()

    def test_unresolvable_ref_path_is_a_usage_error(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        """A path resolve() rejects outright (here a NUL byte) exits 2, not a traceback."""
        client = MagicMock()
        from gflow_cli.cli import main

        with (
            patch("gflow_cli.cli_image.FlowApiClient", client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(main, ["image", "i2i", "a cat", "--ref", "bad\x00ref.png"])

        assert result.exit_code == 2, result.output
        assert "does not exist" in result.output
        client.assert_not_called()


# ---------------------------------------------------------------------------
# batch subcommand — flag contract
# ---------------------------------------------------------------------------


class TestImageBatch:
    """CLI contract tests for `gflow image batch`."""

    def test_batch_help_does_not_mention_same_project(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--same-project must NOT appear in --help output after Phase 4 removal."""
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "batch", "--help"])

        assert result.exit_code == 0, f"--help should succeed:\n{result.output}"
        assert "--same-project" not in result.output

    def test_batch_help_describes_always_same_project(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--help must explain that all prompts share one project and mention jitter."""
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "batch", "--help"])

        assert result.exit_code == 0, f"--help should succeed:\n{result.output}"
        lower = result.output.lower()
        # Always-same-project semantics must be described.
        assert (
            "same project" in lower
            or "one project" in lower
            or "shared project" in lower
            or "flow project" in lower
        )
        # Anti-bot jitter rationale must be visible.
        assert "jitter" in lower

    def test_batch_rejects_same_project_flag(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Passing --same-project must produce exit 2 (unknown option) after removal."""
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        manifest = tmp_path / "prompts.tsv"
        manifest.write_text("a cat\n")
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "batch", str(manifest), "--same-project"])

        assert result.exit_code == 2, (
            f"--same-project should be rejected as unknown option, got:\n{result.output}"
        )


# ---------------------------------------------------------------------------
# --transport flag (A.6)
# ---------------------------------------------------------------------------


class TestTransportFlag:
    """--transport flag wiring tests for image subcommands."""

    def test_t2i_help_shows_transport_flag(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "t2i", "--help"])

        assert result.exit_code == 0, f"--help should succeed:\n{result.output}"
        assert "--transport" in result.output

    def test_i2i_help_shows_transport_flag(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "i2i", "--help"])

        assert result.exit_code == 0, f"--help should succeed:\n{result.output}"
        assert "--transport" in result.output

    def test_upload_help_shows_transport_flag(
        self, runner: CliRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
        from gflow_cli.cli import main

        result = runner.invoke(main, ["image", "upload", "--help"])

        assert result.exit_code == 0, f"--help should succeed:\n{result.output}"
        assert "--transport" in result.output

    def test_t2i_rejects_unknown_transport_value(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "t2i", "a cat", "--transport", "nonsense_xyz"],
        )

        assert result.exit_code != 0
        assert "nonsense_xyz" in result.output or "invalid value" in result.output.lower()

    def test_t2i_accepts_valid_transport_evaluate_fetch(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Experimental keys are gated behind GFLOW_CLI_EXPERIMENTAL_TRANSPORTS=1 at
        # the CLI Choice list (AUDIT_E1 Section B). Set env + reload so the Click
        # decorator picks up the expanded transport_choices().
        import importlib

        import gflow_cli.cli as _cli_mod
        import gflow_cli.cli_image as _cli_image_mod

        monkeypatch.setenv("GFLOW_CLI_EXPERIMENTAL_TRANSPORTS", "1")
        importlib.reload(_cli_image_mod)
        importlib.reload(_cli_mod)

        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client) as mock_cls,
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(
                _cli_mod.main,
                ["image", "t2i", "a cat", "--transport", "evaluate_fetch", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        # transport value must be forwarded to FlowApiClient constructor
        _, kwargs = mock_cls.call_args
        assert kwargs.get("transport") == "evaluate_fetch"

    def test_t2i_accepts_valid_transport_bearer(
        self, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import importlib

        import gflow_cli.cli as _cli_mod
        import gflow_cli.cli_image as _cli_image_mod

        monkeypatch.setenv("GFLOW_CLI_EXPERIMENTAL_TRANSPORTS", "1")
        importlib.reload(_cli_image_mod)
        importlib.reload(_cli_mod)

        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client) as mock_cls,
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            result = runner.invoke(
                _cli_mod.main,
                ["image", "t2i", "a cat", "--transport", "bearer", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        _, kwargs = mock_cls.call_args
        assert kwargs.get("transport") == "bearer"


# ---------------------------------------------------------------------------
# OperationRecorder integration tests
# ---------------------------------------------------------------------------


class TestRecorderIntegration:
    def test_upload_records_upload_image(self, runner: CliRunner, tmp_path: Path) -> None:
        png = tmp_path / "hero.png"
        png.write_bytes(_PNG)
        client = _make_mock_client(asset_name="asset-uuid-123")
        recorder = FakeRecorder()

        with (
            patch("gflow_cli.cli_image_upload.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image_upload._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image_upload._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "upload", str(png)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        assert len(recorder.uploads) == 1
        rec = recorder.uploads[0]
        assert rec["profile_name"] == "default"
        assert rec["profile_dir"] == tmp_path / "prof"
        assert rec["image_path"] == png
        assert rec["asset"].name == "asset-uuid-123"
        assert rec["project"].project_id == "proj-1"
        assert recorder.closed

    def test_t2i_records_generated_images_after_download(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        recorder = FakeRecorder()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        assert len(recorder.generated) == 1
        rec = recorder.generated[0]
        assert rec["operation_kind"] == "t2i"
        assert rec["input_media_ids"] == []
        assert rec["profile_name"] == "default"
        assert rec["profile_dir"] == tmp_path / "prof"
        assert rec["images"] == images
        assert len(rec["saved_paths"]) == 1
        assert recorder.closed

    def test_t2i_records_cloud_storage_info_after_download(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        from gflow_cli.storage import CloudStorageInfo

        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        recorder = FakeRecorder()
        out_dir = tmp_path / "out"
        cloud_info = CloudStorageInfo(
            uri="s3://bucket/prefix/images/2026-05-28/m1_1.png",
            provider="s3",
        )

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
            patch(
                "gflow_cli.cli_image.cloud_info_from_path",
                return_value=cloud_info,
                create=True,
            ) as cloud_info_mock,
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        rec = recorder.generated[0]
        assert rec["cloud_storage_infos"] == [cloud_info]
        cloud_info_mock.assert_called_once_with(rec["saved_paths"][0])

    def test_t2i_records_corrected_extension_when_bytes_are_jpeg(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        """Issue #96 end-to-end: when Flow's CDN serves JPEG bytes for a
        `.png` target, the recorder must receive the corrected `.jpg` path
        — not the original `.png`. This is the surface that broke in PR #93;
        unit + transport tests would have passed there too."""
        images = [_make_generated_image(media_name="m1")]
        # JFIF header followed by padding — sniffer detects this as .jpg.
        jpeg_payload = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64
        client = _make_t2i_client(images=images, payload=jpeg_payload)
        recorder = FakeRecorder()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        rec = recorder.generated[0]
        # Recorder receives the post-rename path — historical trap surface.
        assert len(rec["saved_paths"]) == 1
        saved = rec["saved_paths"][0]
        assert saved.suffix == ".jpg", f"recorder got {saved!r}, expected .jpg"
        assert saved.exists()
        assert saved.read_bytes() == jpeg_payload
        # No stale `.png` left in the output directory.
        assert list(out_dir.rglob("*.png")) == []

    def test_i2i_records_inputs_and_outputs(self, runner: CliRunner, tmp_path: Path) -> None:
        # Post-PR-#50 i2i flow distinguishes two ref shapes:
        #   1. Already-uploaded UUID ref — persists as input_media_ids.
        #   2. Local-file ref — bound via the editor's media dialog by the
        #      transport; has NO Flow media_id at recorder time, so it MUST
        #      NOT appear in input_media_ids.
        png = tmp_path / "hero.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        existing_uuid = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2"
        images = [_make_generated_image(media_name="out-img-1")]
        # upload_uuid is unused on the new flow (transport binds local refs
        # directly) but the helper still requires the kwarg.
        client = _make_i2i_client(images=images, upload_uuid=existing_uuid)
        recorder = FakeRecorder()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "make cinematic",
                    "--ref",
                    existing_uuid,  # UUID ref — persists
                    "--ref",
                    str(png),  # local file ref — invisible to recorder
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        assert len(recorder.generated) == 1
        rec = recorder.generated[0]
        assert rec["operation_kind"] == "i2i"
        # Only the UUID ref reaches the recorder. The local-file ref is bound
        # directly at the transport layer and has no media_id to persist.
        assert rec["input_media_ids"] == [existing_uuid]
        assert recorder.closed

    def test_t2i_persistence_failure_after_success_warns_and_succeeds(
        self,
        runner: CliRunner,
        tmp_path: Path,
        install_log_capture: structlog.testing.LogCapture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from gflow_cli.errors import DataStoreError

        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        out_dir = tmp_path / "out"

        class FailingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataStoreError("simulated write failure")

        recorder = FailingRecorder()

        # Reset structlog so the install_log_capture fixture's configure() takes effect.
        structlog.reset_defaults()
        # Re-install capture after reset (install_log_capture ran before reset).
        cap = structlog.testing.LogCapture()
        structlog.configure(
            processors=[structlog.contextvars.merge_contextvars, cap],
        )

        # Prevent CLI bootstrap from overwriting the test's LogCapture chain.
        import gflow_cli.cli as _cli_mod

        monkeypatch.setattr(_cli_mod, "configure_logging", lambda *a, **kw: None)

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        # Command must succeed despite recorder failure
        assert result.exit_code == 0, result.output
        # Saved file must be preserved
        written = list(out_dir.rglob("*.png"))
        assert len(written) == 1, f"Expected 1 file, got {written}"
        # structlog warning must be emitted
        events = [e["event"] for e in cap.entries]
        assert "data.persistence_failed_after_success" in events


# ---------------------------------------------------------------------------
# #281 — pre-download attribution guard + collision escalation
#
# The guard logic itself now lives on ``OperationRecorder.verify_media_attribution``
# (issue #283 consolidation) and is unit-tested in ``tests/data/test_recorder.py``.
# The wiring coverage below (``TestMediaAttributionGuardWiring``) proves each CLI
# generation flow actually calls it before downloading.
# ---------------------------------------------------------------------------


class TestRecordGeneratedImagesSafeEscalation:
    """Unit coverage for the ``_record_generated_images_safe`` collision escalation:
    ``DataIntegrityError`` (constraint violation on write) MUST become a hard
    ``MediaAttributionError`` — the DB is the last line of defense against a
    downloaded file that turns out to collide with an existing asset — while a
    generic ``DataStoreError`` keeps the pre-#281 warn-only behaviour."""

    @staticmethod
    def _call(recorder: FakeRecorder, *, tmp_path: Path) -> None:
        from gflow_cli.api.dto import ProjectInfo
        from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
        from gflow_cli.cli_image import _record_generated_images_safe

        image = _make_generated_image(media_name="m1")
        _record_generated_images_safe(
            recorder,  # type: ignore[arg-type]
            profile_name="default",
            profile_dir=tmp_path / "prof",
            project=ProjectInfo(project_id="p1", title="gflow-cli t2i"),
            project_created=True,
            request=GenerateImageRequest(
                prompt="a cat", aspect=Aspect.PORTRAIT, model=Model.NARWHAL
            ),
            images=[image],
            saved_paths=[tmp_path / "m1_1.png"],
            input_media_ids=[],
            operation_kind="t2i",
        )

    def test_data_integrity_error_escalates_to_media_attribution_error(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.errors import DataIntegrityError, MediaAttributionError

        class _RaisingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataIntegrityError(
                    detail="UNIQUE constraint failed", route="data.upsert_asset"
                )

        with pytest.raises(MediaAttributionError) as exc_info:
            self._call(_RaisingRecorder(), tmp_path=tmp_path)

        message = str(exc_info.value)
        assert "m1" in message
        assert "m1_1.png" in message

    def test_unrelated_data_integrity_route_still_warns_and_does_not_raise(
        self, tmp_path: Path
    ) -> None:
        """Route-scoped escalation (#281/#282 review): a ``DataIntegrityError``
        whose route is NOT the asset-collision constraint (e.g. a bare
        ``link_operation_asset`` write failure) is unrelated to media
        attribution and must fall through to the same warn-and-continue path
        as a plain ``DataStoreError`` — never escalated."""
        from gflow_cli.errors import DataIntegrityError

        class _RaisingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataIntegrityError(
                    detail="FK constraint failed", route="data.link_operation_asset"
                )

        # Must return normally — an unrelated DataIntegrityError route is warn-only.
        self._call(_RaisingRecorder(), tmp_path=tmp_path)

    def test_generic_data_store_error_still_warns_and_does_not_raise(self, tmp_path: Path) -> None:
        from gflow_cli.errors import DataStoreError

        class _RaisingRecorder(FakeRecorder):
            def record_generated_images(self, **kwargs: object) -> None:
                raise DataStoreError(detail="disk full", route="test")

        # Must return normally — a generic DataStoreError is warn-only, never fatal.
        self._call(_RaisingRecorder(), tmp_path=tmp_path)


class TestMediaAttributionGuardWiring:
    """CLI-level proof that the guard is actually called in each generation flow
    (t2i, i2i) — not just defined. Exit code 26 == MediaAttributionError."""

    def test_t2i_fails_fast_when_driver_returns_already_recorded_media(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        images = [_make_generated_image(media_name="m1")]
        client = _make_t2i_client(images=images)
        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"m1"}
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(out_dir)],
            )

        assert result.exit_code == 26, result.output
        client.download_image.assert_not_called()
        assert recorder.generated == []
        assert list(out_dir.rglob("*.png")) == []

    def test_i2i_fails_fast_when_driver_returns_already_recorded_media(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        existing_uuid = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2"
        images = [_make_generated_image(media_name="out-img-1")]
        client = _make_i2i_client(images=images, upload_uuid=existing_uuid)
        recorder = FakeRecorder()
        recorder.recorded_media_ids = {"out-img-1"}
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image.OperationRecorder.open", return_value=recorder),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "i2i", "make cinematic", "--ref", existing_uuid, "--out", str(out_dir)],
            )

        assert result.exit_code == 26, result.output
        client.download_image.assert_not_called()
        assert recorder.generated == []


class TestImageProjectFlag:
    """`--project <id>` makes image gen run in an existing project (no scratch)."""

    def test_i2i_uses_given_project(self, runner: CliRunner, tmp_path: Path) -> None:
        # A UUID ref keeps _classify_ref off the filesystem.
        uuid = "11111111-1111-1111-1111-111111111111"
        client = _make_i2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "stylize",
                    "--ref",
                    uuid,
                    "--project",
                    "PROJ123",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        # The given project is used verbatim and no scratch project is created.
        client.create_project.assert_not_called()
        call = client.generate_image.await_args
        assert call is not None
        assert call.kwargs["project_id"] == "PROJ123"

    def test_i2i_scopes_catalog_refs_to_the_given_project(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        """#995: UUID refs are looked up against the project being generated in, so a
        catalogued image of that project can be referenced in place on flow.google.com."""
        uuid = "11111111-1111-1111-1111-111111111111"
        client = _make_i2i_client()
        seen: dict[str, object] = {}

        def _spy(refs: list[object], profile_name: str, *, project_id: str | None = None):
            seen["project_id"] = project_id
            return refs

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image._enrich_uuid_refs", side_effect=_spy),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "stylize",
                    "--ref",
                    uuid,
                    "--project",
                    "PROJ123",
                    "--out",
                    str(tmp_path / "o"),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        assert seen["project_id"] == "PROJ123"

    def test_t2i_uses_given_project(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _make_t2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--project", "PROJ123", "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.create_project.assert_not_called()
        call = client.generate_image.await_args
        assert call is not None
        assert call.kwargs["project_id"] == "PROJ123"

    def test_i2i_without_project_still_creates_scratch(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        # Backward-compat: omitting --project keeps the old create-a-project behavior.
        uuid = "11111111-1111-1111-1111-111111111111"
        client = _make_i2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "i2i", "stylize", "--ref", uuid, "--out", str(out_dir)],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        client.create_project.assert_awaited_once_with(title="stylize")


class TestReferenceEntityFlag:
    """`--reference-entity` / `--reference-entity-name` flow into the request."""

    def test_i2i_reference_entity_flag(self, runner: CliRunner, tmp_path: Path) -> None:
        uuid = "11111111-1111-1111-1111-111111111111"
        client = _make_i2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "stylize",
                    "--ref",
                    uuid,
                    "--project",
                    "P",
                    "--reference-entity",
                    "e1",
                    "--reference-entity",
                    "e2",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        req = client.generate_image.await_args.kwargs["req"]
        assert req.reference_entities == ("e1", "e2")

    def test_t2i_reference_entity_with_name(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _make_t2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "t2i",
                    "a hero",
                    "--project",
                    "P",
                    "--reference-entity",
                    "ent-1",
                    "--reference-entity-name",
                    "Stacky",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        req = client.generate_image.await_args.kwargs["req"]
        assert req.reference_entities == ("ent-1",)
        assert req.reference_entity_names == ("Stacky",)


class TestImageIdValidation:
    """--project / --reference-entity ids are validated at the CLI boundary
    (they reach page.goto + a CSS selector)."""

    def test_t2i_rejects_bad_project_id(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main, ["image", "t2i", "a cat", "--project", "bad/id"], catch_exceptions=False
        )
        assert result.exit_code == 2, result.output
        assert "project id" in result.output.lower()

    def test_i2i_rejects_bad_entity_id(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            [
                "image",
                "i2i",
                "x",
                "--ref",
                "11111111-1111-1111-1111-111111111111",
                "--reference-entity",
                "bad id with spaces",
            ],
            catch_exceptions=False,
        )
        assert result.exit_code == 2, result.output
        assert "reference-entity" in result.output.lower()


class TestT2iEntityGuards:
    """t2i restricts --reference-entity to single-prompt mode; --project batches."""

    def test_multiprompt_with_project_runs_the_batch_in_it(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        from gflow_cli.cli import main

        async def _fake_run_batch(**_kwargs: object) -> list[object]:
            return []

        with (
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "p"),
            patch("gflow_cli.cli_image.run_image_batch", side_effect=_fake_run_batch) as run,
            patch("gflow_cli.cli_image.render_image_batch_summary", return_value=0),
        ):
            result = runner.invoke(
                main,
                ["image", "t2i", "a", "b", "--project", "P", "--out", str(tmp_path / "o")],
                catch_exceptions=False,
            )
        assert result.exit_code == 0, result.output
        assert run.call_args.kwargs["project_id"] == "P"

    def test_multiprompt_project_name_titles_the_batch_project(
        self, runner: CliRunner, tmp_path: Path
    ) -> None:
        # #975: --project-name was accepted on a multi-prompt run and then dropped.
        from gflow_cli.cli import main

        async def _fake_run_batch(**_kwargs: object) -> list[object]:
            return []

        with (
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "p"),
            patch("gflow_cli.cli_image.run_image_batch", side_effect=_fake_run_batch) as run,
            patch("gflow_cli.cli_image.render_image_batch_summary", return_value=0),
        ):
            result = runner.invoke(
                main,
                ["image", "t2i", "a", "b", "--project-name", "My shoot", "--out", str(tmp_path)],
                catch_exceptions=False,
            )
        assert result.exit_code == 0, result.output
        assert run.call_args.kwargs["project_title"] == "My shoot"

    def test_multiprompt_with_entity_errors(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main, ["image", "t2i", "a", "b", "--reference-entity", "e1"], catch_exceptions=False
        )
        assert result.exit_code == 2, result.output
        assert "single-prompt only" in result.output


class TestI2iCapCountsEntities:
    def test_i2i_cap_counts_refs_plus_entities(self, runner: CliRunner) -> None:
        # imagen4 caps at 3; 2 image refs + 2 entities = 4 → rejected at CLI.
        from gflow_cli.cli import main

        args = ["image", "i2i", "x", "--model", "imagen4"]
        for u in (
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
        ):
            args += ["--ref", u]
        args += ["--reference-entity", "ent-1", "--reference-entity", "ent-2"]
        result = runner.invoke(main, args, catch_exceptions=False)
        assert result.exit_code == 2, result.output
        assert "at most 3" in result.output


class TestProjectCreatedRecording:
    """--project (existing) must NOT be recorded as a created project, so the
    recorder won't overwrite the project's real title in the local DB."""

    @staticmethod
    def _fake_recorder(captured: dict) -> MagicMock:
        rec = MagicMock()
        rec.close = MagicMock()
        rec.record_generated_images.side_effect = lambda **kw: captured.update(kw)
        # A bare MagicMock() attribute call returns a (truthy) MagicMock, which
        # would make the #281 pre-download guard think every image is already
        # recorded. Explicitly stub "nothing recorded" like the real recorder.
        rec.is_media_recorded.return_value = False
        return rec

    def test_existing_project_not_marked_created(self, runner: CliRunner, tmp_path: Path) -> None:
        captured: dict = {}
        client = _make_t2i_client()
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch(
                "gflow_cli.cli_image.OperationRecorder.open",
                return_value=self._fake_recorder(captured),
            ),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--project", "PROJ123", "--out", str(tmp_path / "o")],
                catch_exceptions=False,
            )
        assert result.exit_code == 0, result.output
        assert captured.get("project_created") is False

    def test_scratch_project_marked_created(self, runner: CliRunner, tmp_path: Path) -> None:
        captured: dict = {}
        client = _make_t2i_client()
        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
            patch(
                "gflow_cli.cli_image.OperationRecorder.open",
                return_value=self._fake_recorder(captured),
            ),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                ["image", "t2i", "a cat", "--out", str(tmp_path / "o")],
                catch_exceptions=False,
            )
        assert result.exit_code == 0, result.output
        assert captured.get("project_created") is True


class TestImageInstructionsFlag:
    def test_t2i_passes_instructions(self, runner: CliRunner, tmp_path: Path) -> None:
        client = _make_t2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "t2i",
                    "a cat",
                    "--instruction",
                    "do X",
                    "--instruction",
                    "do Y",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        from gflow_cli.api.image import AgentInstruction

        assert req.instructions == (
            AgentInstruction("do X"),
            AgentInstruction("do Y"),
        )

    def test_i2i_passes_instructions(self, runner: CliRunner, tmp_path: Path) -> None:
        uuid = "11111111-1111-1111-1111-111111111111"
        client = _make_i2i_client()
        out_dir = tmp_path / "out"

        with (
            patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
            patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
            patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        ):
            from gflow_cli.cli import main

            result = runner.invoke(
                main,
                [
                    "image",
                    "i2i",
                    "stylize",
                    "--ref",
                    uuid,
                    "--instruction",
                    "do Z",
                    "--out",
                    str(out_dir),
                ],
                catch_exceptions=False,
            )

        assert result.exit_code == 0, result.output
        call = client.generate_image.await_args
        assert call is not None
        req = call.kwargs["req"]
        from gflow_cli.api.image import AgentInstruction

        assert req.instructions == (AgentInstruction("do Z"),)

    def test_t2i_instructions_rejects_multi_prompt(self, runner: CliRunner) -> None:
        from gflow_cli.cli import main

        result = runner.invoke(
            main,
            ["image", "t2i", "first", "second", "--instruction", "do X"],
            catch_exceptions=False,
        )

        assert result.exit_code == 2, result.output
        assert "single-prompt" in result.output


def test_image_batch_gflow_error_before_any_prompt_exits_with_its_code(tmp_path: Path) -> None:
    """`image batch` on the migrated host exits 36 with the error's message instead of a
    traceback and exit 1."""
    from gflow_cli.cli import main
    from gflow_cli.errors import FlowHostMigratedError

    async def _raise(**_kwargs: object) -> list[object]:
        raise FlowHostMigratedError(detail="Flow served the migrated flow.google.com frontend")

    manifest = tmp_path / "prompts.tsv"
    manifest.write_text("a red brick\na blue brick\n")
    with (
        patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "profile"),
        patch("gflow_cli.cli_image.run_manifest_image_batch", side_effect=_raise),
    ):
        result = CliRunner().invoke(
            main, ["image", "batch", str(manifest), "--out", str(tmp_path / "out")]
        )

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 36, result.output
    assert "migrated flow.google.com frontend" in result.output


def test_image_batch_partial_failure_lists_saved_images_then_exits(tmp_path: Path) -> None:
    """A fail-fast stop after some prompts finished prints the saved paths and the error,
    and exits with the error's code, instead of a traceback."""
    from gflow_cli.cli import main
    from gflow_cli.errors import BatchPartialError, exit_code_for
    from gflow_cli.image_batch import BatchOutcome, BatchPromptItem

    saved = tmp_path / "out" / "prompt_0_0.jpg"
    error = BatchPartialError(
        detail="prompt 2 failed",
        partial_results=(
            BatchOutcome(
                index=0,
                prompt=BatchPromptItem(text="a red brick"),
                status="ok",
                saved_paths=[saved],
            ),
        ),
    )

    async def _raise(**_kwargs: object) -> list[object]:
        raise error

    manifest = tmp_path / "prompts.tsv"
    manifest.write_text("a red brick\na blue brick\n")
    with (
        patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "profile"),
        patch("gflow_cli.cli_image.run_manifest_image_batch", side_effect=_raise),
    ):
        result = CliRunner(env={"COLUMNS": "400"}).invoke(
            main, ["image", "batch", str(manifest), "--out", str(tmp_path / "out")]
        )

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == exit_code_for(error), result.output
    assert "prompt_0_0.jpg" in result.output
    assert "prompt 2 failed" in result.output
