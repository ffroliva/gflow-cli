"""Batch, data-store, local media, chain and sync errors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gflow_cli._errors.base import Charged, GFlowError
from gflow_cli._errors.config import ConfigurationError


class BatchPartialError(GFlowError):
    """Raised by `generate_images_batch` under fail-fast when one prompt failed
    after others already produced ready-to-download results.

    Carries `partial_results` (tuple of completed `BatchSubmissionResult`)
    so the orchestrator can still download the user's already-paid-for
    images before surfacing the underlying error.
    """

    problem_type = "https://gflow-cli.dev/errors/batch-partial"
    charged = "no"
    next_action = "reconcile"
    title = "Batch partially failed"
    _default_remediation = (
        "One or more prompts in the batch failed; check individual prompt errors "
        "or retry the failed items."
    )

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        partial_results: tuple[Any, ...] = (),
        cause: Exception | None = None,
        charged: Charged | None = None,
    ) -> None:
        from gflow_cli.errors import is_retryable  # call time: gflow_cli.errors imports this module

        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
        )
        self.partial_results = partial_results
        self.cause = cause
        self.charged = charged or getattr(cause, "charged", "no")
        if isinstance(cause, GFlowError):
            self.next_action = cause.resolved_next_action()
            self.retryable = is_retryable(cause)


class BatchIntegrityError(GFlowError):
    """Raised by the orchestrator after a batch returns when the on-disk file
    count does not match the expected count. Catches silent mis-delivery
    even when transport-layer status is reported as 'ok'.
    """

    problem_type = "https://gflow-cli.dev/errors/batch-integrity"
    charged = "no"
    next_action = "reconcile"
    title = "Batch integrity check failed"
    _default_remediation = (
        "The downloaded image count did not match expectations. Check the missing files and "
        "resolve the download or integrity issue before taking further action; do not rerun "
        "the batch, because image generation is free but a rerun may create duplicate images."
    )

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        prompt_indices: tuple[int, ...] = (),
    ) -> None:
        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
        )
        self.prompt_indices = prompt_indices


class DataStoreError(GFlowError):
    """Raised when the local data layer cannot open, read, or write SQLite."""

    problem_type = "https://gflow-cli.dev/errors/data-store"
    charged = "maybe"
    next_action = "fix_input"
    title = "Data store error"
    _default_remediation = "Check database file permissions or run 'gflow data errors prune'"


class DataMigrationError(DataStoreError):
    """Raised when local SQLite schema migration cannot proceed safely."""

    problem_type = "https://gflow-cli.dev/errors/data-migration"
    charged = "maybe"
    next_action = "fix_input"
    title = "Data migration error"


class DataIntegrityError(DataStoreError):
    """Raised when repository writes violate expected local DB constraints."""

    problem_type = "https://gflow-cli.dev/errors/data-integrity"
    charged = "maybe"
    next_action = "fix_input"
    title = "Data integrity error"


class FrameExtractionError(GFlowError):
    """Raised when the video-chain last-frame extractor cannot produce a frame.

    Covers the missing-optional-dependency case (the ``chain`` extra was
    skipped, so ``av`` and/or ``pillow`` are absent) and an undecodable /
    truncated input video. The remediation names the extra AND its required packages
    carries so an operator hitting the missing-dependency path can self-serve —
    it used to say only "PyAV", which left a missing Pillow undiagnosable (#813).
    """

    problem_type = "https://gflow-cli.dev/errors/frame-extraction"
    charged = "maybe"
    next_action = "fix_input"
    title = "Last-frame extraction failed"
    _default_remediation = (
        "Verify input video file is readable and non-corrupt. Ensure the "
        "gflow-cli[chain] extra and its packages (av, pillow) are "
        "installed: pip install 'gflow-cli[chain]'"
    )


class VideoAssemblyError(GFlowError):
    """Raised when local video or audio inputs cannot be assembled."""

    problem_type = "https://gflow-cli.dev/errors/video-assembly"
    charged = "no"
    next_action = "fix_input"
    title = "Local video assembly failed"
    _default_remediation = (
        "Check that the local media files are readable and the output path is writable."
    )


class SvgConversionError(GFlowError):
    """Raised when local SVG files cannot be converted into a PowerPoint deck."""

    problem_type = "https://gflow-cli.dev/errors/svg-conversion"
    charged = "no"
    next_action = "fix_input"
    title = "SVG to PowerPoint conversion failed"
    _default_remediation = (
        "Check that each input is a readable SVG without a DTD, that the output path ends in "
        ".pptx and does not exist yet, and that the [pptx] extra is installed."
    )


class VideoProcessingError(FrameExtractionError):
    """Raised when local video decoding or caption rendering fails."""

    problem_type = "https://gflow-cli.dev/errors/video-processing"
    title = "Video processing failed"
    charged = "no"
    next_action = "fix_input"
    _default_remediation = "Check that the local video is readable and its codecs are supported."


class ChainPartialError(GFlowError):
    """Raised when a sequential video chain fails mid-way after earlier links
    already produced ready-on-disk clips.

    Mirrors ``BatchPartialError`` but for the video chain: ``partial_results``
    carries the ``Path`` of each completed link so the already-paid-for clips
    are surfaced rather than lost. The default is an empty (but present) list —
    a chain that fails before its first link completes is still a valid partial
    with zero results, NEVER ``None``.
    """

    problem_type = "https://gflow-cli.dev/errors/chain-partial"
    # ``yes`` once a link completed (set per instance); raised at link 0 too.
    charged = "maybe"
    next_action = "reconcile"
    title = "Video chain partially failed"
    _default_remediation = (
        "An earlier link in the chain succeeded but a later one failed. The "
        "completed clips are preserved; re-run with --resume-from to continue "
        "from the first failed link instead of regenerating the whole chain."
    )

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        partial_results: list[Path] | None = None,
        completed_media_ids: list[str] | None = None,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
        )
        self.partial_results: list[Path] = partial_results if partial_results is not None else []
        self.cause = cause
        #: Media ids of the links Flow made and billed: the handle to reconcile them.
        self.completed_media_ids: list[str] = list(completed_media_ids or [])
        if self.partial_results:
            self.charged = "yes"


class ChainManifestError(ConfigurationError):
    """Raised when a chain manifest file cannot be parsed into chain links.

    A configuration/input error (bad JSON, missing ``prompt``, unknown model
    alias, non-int duration, invalid aspect, or an empty manifest). The
    ``detail`` cites the offending line number where applicable. Inherits
    ``ConfigurationError``'s exit code (11) via the EXIT_CODE_MAP isinstance
    walk — no dedicated code is needed because, like other configuration
    mistakes, it is a "fix your input and re-run" failure.
    """

    problem_type = "https://gflow-cli.dev/errors/chain-manifest"
    charged = "no"
    next_action = "fix_input"
    title = "Chain manifest is invalid"
    _default_remediation = (
        "Fix the chain manifest: it is a JSONL file with one JSON object per "
        'line, each requiring a non-empty "prompt"; optional per-link overrides '
        'are "model", "duration" (int), and "aspect" (9:16 | 16:9 | 1:1). '
        "Blank lines and lines starting with # are ignored, but at least one "
        "valid link is required."
    )


class SyncPartialError(GFlowError):
    """Raised when ``gflow data sync --names`` succeeds for some projects but
    fails for others (#543).

    Mirrors ``ChainPartialError``/``BatchPartialError``: the writes for the
    projects that succeeded are already committed; ``summary`` carries the
    :class:`gflow_cli.services.catalog_sync.SyncSummary` (typed loosely here to
    keep the error modules dependency-light) including the per-project failure records.
    Retryable — sync is idempotent, so a re-run continues where it left off.
    """

    problem_type = "https://gflow-cli.dev/errors/sync-partial"
    charged = "no"
    next_action = "retry"
    title = "Catalog sync partially failed"
    _default_remediation = (
        "Some projects synced; others failed. Sync is idempotent — re-run "
        "`gflow data sync --names` and it continues where it left off, "
        "revisiting only rows that are still nameless."
    )

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        summary: Any = None,
    ) -> None:
        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
        )
        #: SyncSummary of the run (None when raised outside run_sync).
        self.summary = summary
