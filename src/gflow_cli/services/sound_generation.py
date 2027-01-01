"""Generate a sound plan: keep what exists, cap the spend, halt on a refusal (#1797).

The use case behind ``gflow audio generate`` and the ``gflow_generate_audio`` MCP tool.
Every sound's outcome and provenance is recorded in ``manifest.json`` in the output folder.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import threading
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from gflow_cli import json_output
from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import ConfigurationError, CreditCapExceededError, GFlowError
from gflow_cli.services.run_lock import run_lock
from gflow_cli.services.sound_generators import (
    ElevenLabsSoundGenerator,
    FlowMusicSoundGenerator,
    OpenverseSoundGenerator,
    SourceRouterSoundGenerator,
)
from gflow_cli.services.sound_generators._audio_fit import fit_audio_with_duration
from gflow_cli.services.sound_plan import (
    Cost,
    Provenance,
    Sound,
    SoundPlan,
    SoundStatus,
    parse_sound_plan,
)
from gflow_cli.services.speech_ports import GenerationStoppedError, SoundGenerator

MANIFEST = "manifest.json"
_FREE_SOURCES = frozenset({"openverse"})
_COMPLETE_AUDIO_EXTS = ("wav", "mp3", "m4a", "ogg", "flac", "webm")


def is_free_source(source: object) -> bool:
    """Whether *source* is a free library that never charges credits."""
    return isinstance(source, str) and source in _FREE_SOURCES


@dataclass(frozen=True)
class SoundOutcome:
    sound: Sound
    path: Path
    status: SoundStatus
    provenance: Provenance | None = None
    error: str | None = None
    # Charged sounds that did not replace the file, oldest first: provenance, ``part``, the
    # file holding the paid bytes (None when they were lost), and their ``sha256``. Dropped
    # once ``made``, or when a kept file holds that attempt's bytes.
    failed_attempts: tuple[dict[str, Any], ...] = ()
    # The digest of the bytes *provenance* paid for, so a later run knows the file is still them.
    sha256: str | None = None
    # Earlier songs replaced via --force (#2370), kept flat (no nested previous_songs).
    previous_songs: tuple[dict[str, Any], ...] = ()
    # Overrides ``sound.file`` when a failed re-cut preserves the prior cut filename (#2370).
    file_name: str | None = None

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.sound.id,
            "file": self.file_name or self.sound.file,
            "status": self.status,
        }
        if self.provenance is not None:
            out.update(self.provenance.payload())
        if self.sha256 is not None:
            out["sha256"] = self.sha256
        if self.error is not None:
            out["error"] = self.error
        if self.failed_attempts:
            out["failed_attempts"] = list(self.failed_attempts)
        if self.previous_songs:
            out["previous_songs"] = list(self.previous_songs)
        return out


class _NotPublishedError(Exception):
    """A charged sound that was not saved under its name; *kept* holds its bytes, if any."""

    def __init__(self, error: ConfigurationError, kept: Path | None) -> None:
        super().__init__(error.detail)
        self.error = error
        self.kept = None if kept is None else str(kept)


@dataclass
class SoundReport:
    plan_file: Path
    out_dir: Path
    dry_run: bool
    outcomes: list[SoundOutcome] = field(default_factory=list[SoundOutcome])
    spent: int = 0  # the charges the replies stated; a lower bound while ``unknown`` is not empty
    unknown: list[str] = field(default_factory=list[str])  # sounds charged an unstated amount
    expected_cost: int = 0
    halted: GFlowError | None = None
    missed: GFlowError | None = None  # a free library's miss; reported once the run ends
    stopped: bool = False  # the caller asked the run to stop (Ctrl-C, an MCP cancel)
    previous: dict[str, Any] = field(default_factory=dict[str, Any])  # the manifest's records

    @property
    def manifest(self) -> Path | None:
        return None if self.dry_run else self.out_dir / MANIFEST

    @property
    def seconds(self) -> float:
        """The length generated, or to be generated on a dry run."""
        return sum(o.sound.seconds for o in self.outcomes if o.status in ("made", "planned"))

    def payload(self) -> dict[str, Any]:
        """The report shared by the CLI's ``--json`` and the MCP tool."""
        out: dict[str, Any] = {
            "status": "ok",
            "plan": str(self.plan_file),
            "out_dir": str(self.out_dir),
            "manifest": None if self.manifest is None else str(self.manifest),
            "dry_run": self.dry_run,
            "seconds": self.seconds,
            "expected_cost": self.expected_cost,
            "spent": self.spent,
            "spent_is_lower_bound": bool(self.unknown),
            "sounds": [o.record() for o in self.outcomes],
        }
        if self.halted is not None:
            out.update(json_output.error_payload(self.halted))
        return out


def load_sound_plan(plan_file: Path) -> SoundPlan:
    try:
        data = tomllib.loads(plan_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        raise ConfigurationError(
            f"Could not read the sound plan {plan_file}.",
            charged="no",
            remediation_hint="Pass the path of a readable UTF-8 TOML file.",
        ) from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigurationError(
            f"The sound plan {plan_file} is not valid TOML: {exc}",
            charged="no",
            remediation_hint="Fix the TOML syntax of the plan file.",
        ) from exc
    return parse_sound_plan(data)


def generate_sounds(
    plan_file: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
    max_credits: int | None = None,
    profile: str | None = None,
    allow_public_clips: bool = False,
    generator: SoundGenerator | None = None,
    settings: Settings | None = None,
    progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> SoundReport:
    """Run *plan_file*; every validation error is raised before any request.

    *should_stop* is asked before every request; once it answers True the remaining sounds
    are ``skipped`` and the manifest is still written.
    """
    plan, out_dir, gen = check_sound_plan(
        plan_file,
        generator=generator,
        settings=settings,
        profile=profile,
        allow_public_clips=allow_public_clips,
        max_credits=max_credits,
        should_stop=should_stop,
    )
    _check_targets(plan, out_dir)
    report = SoundReport(plan_file, out_dir, dry_run)

    def run_all() -> None:
        report.previous = _read_manifest(out_dir / MANIFEST)
        for sound in plan.sounds:
            report.stopped = report.stopped or should_stop()
            earlier = report.previous.get(sound.id)
            outcome = _run_one(
                sound, out_dir / sound.file, gen, report, force, max_credits, earlier
            )
            report.outcomes.append(outcome)
            if not dry_run:  # after every sound, so a run that dies keeps what it paid for
                _write_manifest(report)
            if progress is not None:
                progress(_progress_line(outcome))
        report.halted = report.halted or report.missed

    if dry_run:
        run_all()
        return report
    _make_folder(out_dir)
    with run_lock(
        out_dir / MANIFEST, f"gflow audio generate, pid {os.getpid()}", label="Sound plan"
    ):
        run_all()
    return report


def check_sound_plan(
    plan_file: Path,
    *,
    generator: SoundGenerator | None = None,
    settings: Settings | None = None,
    profile: str | None = None,
    allow_public_clips: bool = False,
    max_credits: int | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> tuple[SoundPlan, Path, SoundGenerator]:
    """The plan, its output folder and generator; reads only the plan, sends and writes nothing."""
    plan = load_sound_plan(plan_file)
    plan_dir = plan_file.resolve().parent
    out_dir = (plan_dir / plan.out).resolve()
    if not out_dir.is_relative_to(plan_dir):
        raise ConfigurationError(
            f"The sound plan's out folder {plan.out!r} must be inside the plan's folder.",
            charged="no",
            remediation_hint="Use a relative out folder without '..'.",
        )
    # a free source spends no credits, so it never mixes units with a paid one
    sources = sorted({sound.source for sound in plan.sounds} - _FREE_SOURCES)
    if max_credits is not None and len(sources) > 1:
        raise ConfigurationError(
            f"Sound plan mixes multiple providers ({', '.join(sources)}); "
            "--max-credits counts one provider's unit at a time.",
            charged="no",
            remediation_hint="Split the plan by source or omit --max-credits.",
        )
    gen = generator or _default_generator(
        settings or get_settings(),
        profile=profile,
        allow_public_clips=allow_public_clips,
        should_stop=should_stop,
    )
    _check_limits(plan, gen)
    return plan, out_dir, gen


async def generate_sounds_until_cancelled(
    run: Callable[..., SoundReport], plan_file: Path, **kwargs: Any
) -> SoundReport:
    """*run* (``generate_sounds``) in a worker thread that a cancellation stops.

    A cancelled await cannot stop a thread, so the cancel sets the run's stop signal and waits
    for the request in flight to finish and the manifest to be written before re-raising.
    """
    stop = threading.Event()
    work = asyncio.ensure_future(
        asyncio.to_thread(run, plan_file, should_stop=stop.is_set, **kwargs)
    )
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.wait({work})
        raise


def _check_limits(plan: SoundPlan, gen: SoundGenerator) -> None:
    """Every sound outside the generator's limits, in one error, before any request."""
    problems: list[str] = []
    for sound in plan.sounds:
        try:
            gen.check(sound)
        except ConfigurationError as exc:
            problems.append(exc.detail)
    if problems:
        raise ConfigurationError(
            "Sound plan: " + " ".join(problems),
            charged="no",
            remediation_hint="Bring each listed sound within its provider's limits.",
        )


def _check_targets(plan: SoundPlan, out_dir: Path) -> None:
    """Refuse non-file targets and cut/complete filename collisions before any request."""
    taken = [s.file for s in plan.sounds if (out_dir / s.file).exists()]
    taken = [name for name in taken if not (out_dir / name).is_file()]
    if taken:
        raise ConfigurationError(
            f"Sound plan: {', '.join(taken)} in {out_dir} is not a file.",
            charged="no",
            remediation_hint="Move or rename it; each sound is saved as <id>.<format>.",
        )
    cut_names = {s.file.casefold(): s.id for s in plan.sounds}
    for sound in plan.sounds:
        if sound.source != "flow-music":
            continue
        for ext in _COMPLETE_AUDIO_EXTS:
            full_name = sound.full_file_name(ext)
            owner = cut_names.get(full_name.casefold())
            if owner is not None:
                raise ConfigurationError(
                    f"Sound plan: {sound.id}'s complete file {full_name} collides with "
                    f"{owner}'s output file.",
                    charged="no",
                    remediation_hint="Rename one of the conflicting sound ids.",
                )


def _make_folder(out_dir: Path) -> None:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigurationError(
            f"Could not create the output folder {out_dir}.",
            charged="no",
            remediation_hint="Set the plan's out to a writable folder path that is not a file.",
        ) from exc


def _run_one(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    force: bool,
    max_credits: int | None,
    earlier: Any,
) -> SoundOutcome:
    """*earlier* is the sound's record from the previous manifest, if any."""
    resumed = _resume_pending(sound, path, report, earlier)
    if resumed is not None:
        return resumed
    if not force and sound.source == "flow-music" and isinstance(earlier, dict):
        reused = _handle_flow_music_reuse(sound, path, gen, report, cast(dict[str, Any], earlier))
        if reused is not None:
            return reused
    if path.exists() and not force:
        return _kept(sound, path, earlier)
    outcome = _attempt(sound, path, gen, report, max_credits, earlier=earlier, force=force)
    if outcome.status == "made":
        return outcome
    carried = (*_earlier_attempts(earlier), *outcome.failed_attempts)
    return replace(outcome, failed_attempts=carried)


def _is_safe_sibling_file(name: Any) -> str | None:
    if not isinstance(name, str) or not name or name in (".", ".."):
        return None
    if "/" in name or "\\" in name or Path(name).name != name:
        return None
    return name


def _has_flow_music_remote(earlier: dict[str, Any]) -> bool:
    return any(
        isinstance(earlier.get(key), str) and bool(earlier.get(key))
        for key in ("audio_url", "wav_url", "public_url", "clip_id")
    )


def _cut_params_changed(sound: Sound, earlier: dict[str, Any]) -> bool:
    raw_start: Any = earlier.get("start")
    prev_start = (
        float(raw_start)
        if isinstance(raw_start, (int, float)) and not isinstance(raw_start, bool)
        else 0.0
    )
    prev_seconds: Any = earlier.get("requested_seconds")
    prev_file: Any = earlier.get("file")
    return (
        sound.start != prev_start
        or (isinstance(prev_seconds, (int, float)) and sound.seconds != float(prev_seconds))
        or (isinstance(prev_file, str) and sound.file != prev_file)
    )


def _recoverable_failed_attempt(earlier: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """Latest flow-music failed attempt with restoration metadata when no active song exists."""
    attempts = _earlier_attempts(earlier)
    for idx in range(len(attempts) - 1, -1, -1):
        entry = attempts[idx]
        if entry.get("source") == "flow-music" and _has_flow_music_remote(entry):
            return idx, entry
    return None


def _handle_flow_music_reuse(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    earlier: dict[str, Any],
) -> SoundOutcome | None:
    full_name = _is_safe_sibling_file(earlier.get("full_file"))
    full_path = path.parent / full_name if full_name else None
    if full_path is not None and full_path.exists() and not full_path.is_file():
        raise ConfigurationError(
            f"Sound plan: {full_name} in {path.parent} is not a file.",
            charged="no",
            remediation_hint="Move or rename it; the complete song is saved as a regular file.",
        )
    needs_recut = (not path.exists()) or _cut_params_changed(sound, earlier)
    has_remote = _has_flow_music_remote(earlier)
    if full_path is not None and full_path.is_file():
        if not needs_recut:
            return _kept(sound, path, earlier)
        return _recut_local_song(sound, path, full_path, report, earlier)
    if full_path is not None or (has_remote and needs_recut):
        return _restore_and_maybe_recut(sound, path, gen, report, earlier, needs_recut=needs_recut)
    if has_remote:
        return _kept(sound, path, earlier)
    if path.exists() or _earlier_provenance(earlier) is not None:
        return None
    return _recover_failed_flow_music(sound, path, gen, report, earlier)


def _recover_failed_flow_music(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    earlier: dict[str, Any],
) -> SoundOutcome | None:
    recoverable = _recoverable_failed_attempt(earlier)
    if recoverable is None:
        return None
    idx, attempt = recoverable
    attempts = _earlier_attempts(earlier)
    remaining = attempts[:idx] + attempts[idx + 1 :]
    rec_full = _is_safe_sibling_file(attempt.get("full_file"))
    rec_path = path.parent / rec_full if rec_full else None
    expected_sha = attempt.get("full_sha256")
    has_matching_file = (
        rec_path is not None
        and rec_path.is_file()
        and (
            not isinstance(expected_sha, str)
            or not expected_sha
            or _sha256(rec_path) == expected_sha
        )
    )
    if rec_path is not None and has_matching_file:
        outcome = _recut_local_song(sound, path, rec_path, report, attempt)
    else:
        outcome = _restore_and_maybe_recut(sound, path, gen, report, attempt, needs_recut=True)
    if outcome.status == "kept":
        return replace(outcome, failed_attempts=remaining)
    return replace(outcome, failed_attempts=attempts)


def _prior_file(earlier: Any) -> str | None:
    if isinstance(earlier, dict):
        name: Any = cast(dict[str, Any], earlier).get("file")
        if isinstance(name, str) and name:
            return name
    return None


def _recut_local_song(
    sound: Sound, path: Path, full_path: Path, report: SoundReport, earlier: dict[str, Any]
) -> SoundOutcome:
    attempts = _earlier_attempts(earlier)
    prev_songs = _earlier_previous_songs(earlier)
    prior_file = _prior_file(earlier)
    if report.halted is not None or report.stopped:
        return SoundOutcome(
            sound,
            path,
            "skipped",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    if report.dry_run:
        return SoundOutcome(
            sound,
            path,
            "kept",
            _earlier_provenance(earlier),
            failed_attempts=attempts,
            previous_songs=prev_songs,
        )
    try:
        raw_audio = full_path.read_bytes()
    except OSError:
        error = ConfigurationError(
            f"Could not read complete song {full_path}.",
            charged="no",
            remediation_hint="Fix the file permissions or remove it to restore from Flow Music.",
        )
        report.halted = error
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=f"{error.title}: {error.detail}",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    return _cut_and_save(sound, path, raw_audio, report, earlier, updates={})


def _restore_and_maybe_recut(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    earlier: dict[str, Any],
    *,
    needs_recut: bool,
) -> SoundOutcome:
    attempts = _earlier_attempts(earlier)
    prev_songs = _earlier_previous_songs(earlier)
    prior_file = _prior_file(earlier)
    if report.halted is not None or report.stopped:
        return SoundOutcome(
            sound,
            path,
            "skipped",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    if report.dry_run:
        return SoundOutcome(
            sound,
            path,
            "kept",
            _earlier_provenance(earlier),
            failed_attempts=attempts,
            previous_songs=prev_songs,
        )
    restore = getattr(gen, "restore_complete_audio", None)
    if not callable(restore):
        error = ConfigurationError(
            f"{sound.id}: Flow Music song is missing locally and this generator cannot restore it.",
            charged="no",
            next_action="fix_input",
            remediation_hint="Restore the file from backup, or run with --force (5 credits).",
        )
        report.halted = error
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=f"{error.title}: {error.detail}",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    try:
        restored = cast(tuple[bytes, str, dict[str, Any]], restore(sound, earlier))
        raw_audio, ext, updates = restored
        full_name = _is_safe_sibling_file(earlier.get("full_file")) or sound.full_file_name(ext)
        _write_atomically(path.parent / full_name, raw_audio, charged="no")
    except GFlowError as exc:
        report.halted = exc
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=f"{exc.title}: {exc.detail}",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    full_sha = hashlib.sha256(raw_audio).hexdigest()
    merged_updates = {**updates, "full_file": full_name, "full_sha256": full_sha}
    if needs_recut:
        return _cut_and_save(sound, path, raw_audio, report, earlier, updates=merged_updates)
    prov = _updated_provenance(earlier, merged_updates)
    return SoundOutcome(
        sound,
        path,
        "kept",
        prov,
        failed_attempts=attempts,
        sha256=_sha256(path),
        previous_songs=prev_songs,
        file_name=prior_file,
    )


def _cut_and_save(
    sound: Sound,
    path: Path,
    raw_audio: bytes,
    report: SoundReport,
    earlier: dict[str, Any],
    *,
    updates: dict[str, Any],
) -> SoundOutcome:
    attempts = _earlier_attempts(earlier)
    prev_songs = _earlier_previous_songs(earlier)
    prior_file = _prior_file(earlier)
    try:
        encoded, delivered_s, measured_full_s = fit_audio_with_duration(
            raw_audio,
            sound.seconds,
            start_seconds=sound.start,
            output_format=sound.effective_format,
            charged="no",
        )
        _write_atomically(path, encoded, charged="no")
    except GFlowError as exc:
        report.halted = exc
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=f"{exc.title}: {exc.detail}",
            failed_attempts=attempts,
            previous_songs=prev_songs,
            file_name=prior_file,
        )
    full_duration = updates.get("full_duration_seconds") or earlier.get("full_duration_seconds")
    cut_updates: dict[str, Any] = {
        **updates,
        "requested_seconds": sound.seconds,
        "delivered_seconds": delivered_s,
        "start": sound.start,
    }
    if full_duration is not None:
        cut_updates["full_duration_seconds"] = full_duration
    elif measured_full_s is not None:
        cut_updates["full_duration_seconds"] = measured_full_s
    prov = _updated_provenance(earlier, cut_updates)
    digest = hashlib.sha256(encoded).hexdigest()
    return SoundOutcome(
        sound,
        path,
        "kept",
        prov,
        failed_attempts=attempts,
        sha256=digest,
        previous_songs=prev_songs,
    )


def _updated_provenance(earlier: dict[str, Any], updates: dict[str, Any]) -> Provenance | None:
    merged = {**earlier, **updates}
    return _earlier_provenance(merged)


def _resume_pending(
    sound: Sound, path: Path, report: SoundReport, earlier: Any
) -> SoundOutcome | None:
    """Finish a sound a stopped run paid for and recorded as pending, with no request.

    Its ``.part`` file is renamed to *path* when it still holds the paid bytes; once *path*
    holds them the sound is kept with that attempt's provenance. None when there is nothing
    to finish, so the sound goes through the usual steps.
    """
    attempt = _pending_attempt(earlier, path)
    if attempt is None:
        return None
    part, digest = Path(attempt["part"]), attempt["sha256"]
    # renamed, and the record was not; a file still matching the earlier record is ambiguous
    if not part.exists() and _sha256(path) == digest != _recorded_sha256(earlier):
        if report.dry_run:
            return SoundOutcome(sound, path, "kept", _earlier_provenance(attempt))
        return _resumed(sound, path, attempt, earlier, report)
    if _sha256(part) != digest:
        return None
    if report.dry_run:  # moves nothing; the real run would keep it without a request
        return SoundOutcome(sound, path, "kept", _earlier_provenance(attempt))
    try:
        _rename(part, path, free=is_free_source(attempt.get("source")))
    except _NotPublishedError as exc:
        report.halted = exc.error
        error = f"{exc.error.title}: {exc.error.detail}"
        attempts = _earlier_attempts(earlier)  # still the paid record of the .part file
        return SoundOutcome(sound, path, "pending", error=error, failed_attempts=attempts)
    return _resumed(sound, path, attempt, earlier, report)


def _resumed(
    sound: Sound,
    path: Path,
    attempt: dict[str, Any],
    earlier: Any,
    report: SoundReport,
) -> SoundOutcome:
    """*path* holds the pending *attempt*'s bytes: commit its complete file and keep provenance."""
    try:
        _commit_pending_complete_part(
            path.parent, attempt, free=is_free_source(attempt.get("source"))
        )
    except _NotPublishedError as exc:
        report.halted = exc.error
        error = f"{exc.error.title}: {exc.error.detail}"
        return SoundOutcome(
            sound,
            path,
            "pending",
            error=error,
            failed_attempts=_earlier_attempts(earlier),
        )
    raw_prev: Any = attempt.get("previous_songs")
    if isinstance(raw_prev, list):
        prev_songs = tuple(
            cast(dict[str, Any], item)
            for item in cast(list[Any], raw_prev)
            if isinstance(item, dict)
        )
    else:
        prev_songs = _earlier_previous_songs(earlier)
    return SoundOutcome(
        sound,
        path,
        "kept",
        _earlier_provenance(attempt),
        failed_attempts=_earlier_attempts(earlier)[:-1],
        sha256=attempt["sha256"],
        previous_songs=prev_songs,
    )


def _commit_pending_complete_part(out_dir: Path, attempt: dict[str, Any], *, free: bool) -> None:
    full_part_raw = attempt.get("full_part")
    full_name = _is_safe_sibling_file(attempt.get("full_file"))
    if not isinstance(full_part_raw, str) or not full_name:
        return
    full_part = Path(full_part_raw)
    if full_part.parent == out_dir and full_part.is_file():
        _rename(full_part, out_dir / full_name, free=free)


def _pending_attempt(earlier: Any, path: Path) -> dict[str, Any] | None:
    """The attempt a run recorded as pending: the last of the record's failed attempts.

    The manifest is only trusted to name a ``.part`` file beside *path*, with its digest.
    """
    attempts = _earlier_attempts(earlier)
    if not attempts or cast(dict[str, Any], earlier).get("status") != "pending":
        return None
    part, digest = attempts[-1].get("part"), attempts[-1].get("sha256")
    own = isinstance(part, str) and _is_own_part(Path(part), path)
    return attempts[-1] if own and isinstance(digest, str) else None


def _is_own_part(part: Path, path: Path) -> bool:
    """Whether *part* is a ``<stem>.<attempt><suffix>.part`` file beside this sound."""
    stem, suffix = re.escape(path.stem), re.escape(path.suffix)
    own = re.fullmatch(rf"{stem}\.\d{{8}}T\d{{6}}-[0-9a-f]{{6}}{suffix}\.part", part.name)
    return part.parent == path.parent and own is not None


def _kept(sound: Sound, path: Path, earlier: Any) -> SoundOutcome:
    provenance = _earlier_provenance(earlier)
    attempts = _earlier_attempts(earlier)
    digest = _sha256(path)
    same = digest is not None and _recorded_sha256(earlier) == digest
    if attempts and not same:  # the user may have renamed a failed attempt's bytes
        adopted, attempts = _adopt_by_content(path, attempts)
        provenance, same = adopted or provenance, adopted is not None
    sha256 = digest if same else None
    return SoundOutcome(
        sound,
        path,
        "kept",
        provenance,
        failed_attempts=attempts,
        sha256=sha256,
        previous_songs=_earlier_previous_songs(earlier),
    )


def _recorded_sha256(earlier: Any) -> object:
    """The digest of the file the record's provenance paid for, if it holds one."""
    return cast(dict[str, Any], earlier).get("sha256") if isinstance(earlier, dict) else None


def _adopt_by_content(
    path: Path, attempts: tuple[dict[str, Any], ...]
) -> tuple[Provenance | None, tuple[dict[str, Any], ...]]:
    """The one attempt the user renamed to *path*, and the attempts left after it.

    Renamed means its ``.part`` file is gone and *path* holds its bytes; when no attempt or
    more than one fits, nothing is adopted and every record stays.
    """
    digest = _sha256(path)
    renamed = [i for i, attempt in enumerate(attempts) if _renamed_to(attempt, digest)]
    if len(renamed) != 1:
        return None, attempts
    index = renamed[0]
    return _earlier_provenance(attempts[index]), attempts[:index] + attempts[index + 1 :]


def _renamed_to(attempt: dict[str, Any], digest: str | None) -> bool:
    part = attempt.get("part")
    return (
        isinstance(part, str)
        and not Path(part).exists()
        and attempt.get("sha256") == digest
        and _earlier_provenance(attempt) is not None
    )


def _sha256(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as file:
            while chunk := file.read(1 << 20):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def _attempt(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    max_credits: int | None,
    *,
    earlier: Any = None,
    force: bool = False,
) -> SoundOutcome:
    if report.halted is not None or report.stopped:
        return SoundOutcome(sound, path, "skipped")
    expected = gen.expected_cost(sound)
    report.halted = _cap_refusal(sound, expected, report, max_credits)
    if report.halted is not None:
        return SoundOutcome(sound, path, "skipped", error=report.halted.detail)
    if report.dry_run:
        report.expected_cost += expected
        return SoundOutcome(sound, path, "planned")
    return _generate(sound, path, gen, report, expected, max_credits, earlier=earlier, force=force)


def _cap_refusal(
    sound: Sound, expected: int, report: SoundReport, max_credits: int | None
) -> CreditCapExceededError | None:
    if is_free_source(sound.source):  # spends nothing, so no earlier charge can push it over
        return None
    if max_credits is not None and report.unknown:
        return CreditCapExceededError(
            f"The charge for {', '.join(report.unknown)} is unknown (the reply stated none), "
            f"so {sound.id} is not sent: the run cannot tell whether it stays within the cap "
            f"of {max_credits}.",
            quoted=None,
            max_credits=max_credits,
        )
    committed = report.expected_cost if report.dry_run else report.spent
    if max_credits is None or committed + expected <= max_credits:
        return None
    return CreditCapExceededError(
        f"{sound.id} is expected to cost {expected} credits, bringing the run to "
        f"{committed + expected}, over the cap of {max_credits}.",
        quoted=committed + expected,
        max_credits=max_credits,
    )


def _generate(
    sound: Sound,
    path: Path,
    gen: SoundGenerator,
    report: SoundReport,
    expected: int,
    max_credits: int | None,
    *,
    earlier: Any = None,
    force: bool = False,
) -> SoundOutcome:
    try:
        made = gen.generate(sound)
    except GenerationStoppedError:
        report.stopped = True
        return SoundOutcome(sound, path, "skipped")
    except GFlowError as exc:
        return _handle_generation_error(sound, path, report, exc, earlier=earlier, force=force)
    provenance = replace(made.provenance, estimated_cost=expected)
    _count_charge(report, sound, provenance.cost)  # first, so a failed write reports charged
    free = is_free_source(provenance.source)
    prev_songs = _archive_previous(earlier) if force else _earlier_previous_songs(earlier)
    paid: dict[str, Any] = {
        **provenance.payload(),
        "sha256": hashlib.sha256(made.audio_bytes).hexdigest(),
    }
    if prev_songs:
        paid["previous_songs"] = list(prev_songs)
    full_part, full_name, stage_err = _stage_complete_file(
        path.parent, sound, made, provenance, free=free
    )
    if stage_err is not None:
        report.halted = stage_err
        attempt = {**paid, "part": None}
        error = f"{stage_err.title}: {stage_err.detail}"
        # Keep restoration metadata in failed_attempts so an active cut keeps its own provenance.
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=error,
            failed_attempts=(attempt,),
            file_name=_prior_file(earlier),
        )
    if full_part is not None and full_name is not None:
        paid["full_part"] = str(full_part)
        paid["full_file"] = full_name
    pending_ref: list[dict[str, Any]] = []

    def record_pending(part: Path) -> None:
        entry = {**paid, "part": str(part)}
        pending_ref.append(entry)
        _record_pending(report, sound, path, entry)

    try:
        _publish(path, made.audio_bytes, record_pending, free=free)
    except _NotPublishedError as exc:
        report.halted = exc.error
        attempt = {**paid, "part": exc.kept}
        error = f"{exc.error.title}: {exc.error.detail}"
        return SoundOutcome(
            sound,
            path,
            "failed",
            error=error,
            failed_attempts=(attempt,),
            file_name=_prior_file(earlier),
        )
    commit_err = _commit_staged_complete(
        path.parent, full_part, full_name, free=free, report=report
    )
    if commit_err is not None:
        return SoundOutcome(
            sound,
            path,
            "pending",
            error=commit_err,
            failed_attempts=(pending_ref[-1],),
            file_name=_prior_file(earlier),
        )
    provenance = _settle_and_check_cap(sound, made, provenance, expected, max_credits, report)
    return SoundOutcome(
        sound, path, "made", provenance, sha256=paid["sha256"], previous_songs=prev_songs
    )


def _settle_and_check_cap(
    sound: Sound,
    made: Any,
    provenance: Provenance,
    expected: int,
    max_credits: int | None,
    report: SoundReport,
) -> Provenance:
    if made.settle_cost is not None:  # the file is saved, so a run stopped here keeps it
        provenance = replace(provenance, cost=made.settle_cost())
        report.unknown.remove(sound.id)
        _count_charge(report, sound, provenance.cost)
    if max_credits is not None and report.spent > max_credits:
        halted = CreditCapExceededError(
            f"{sound.id} was charged more than the {expected} credits expected, bringing the "
            f"run to {report.spent}, over the cap of {max_credits}.",
            quoted=report.spent,
            max_credits=max_credits,
        )
        halted.charged, halted.next_action = "yes", "reconcile"  # the sound was paid and saved
        report.halted = halted
    return provenance


def _handle_generation_error(
    sound: Sound,
    path: Path,
    report: SoundReport,
    exc: GFlowError,
    *,
    earlier: Any = None,
    force: bool = False,
) -> SoundOutcome:
    # A free library's miss (no match, unusable file) fails that sound only; a network,
    # rate-limit or provider error still stops the run.
    if is_free_source(sound.source) and isinstance(exc, ConfigurationError):
        report.missed = report.missed or exc
    else:
        report.halted = exc
    error = f"{exc.title}: {exc.detail}"
    if exc.charged in ("yes", "maybe"):
        _count_charge(report, sound, None)  # no stated charge: ``spent`` is a lower bound
    accepted_prov = cast(Provenance | None, vars(exc).get("accepted_provenance"))
    if accepted_prov is not None:
        return _preserve_failed_cut(sound, path, exc, accepted_prov, error, earlier, force=force)
    job = vars(exc).get("accepted_job")
    if job is None:
        return SoundOutcome(sound, path, "failed", error=error)
    # Recorded as an attempt so a later run keeps the job and the clip URL.
    attempt = {"job": job, "charged": exc.charged, "cost": None, "error": error}
    return SoundOutcome(sound, path, "failed", error=error, failed_attempts=(attempt,))


def _preserve_failed_cut(
    sound: Sound,
    path: Path,
    exc: GFlowError,
    accepted_prov: Provenance,
    error: str,
    earlier: Any,
    *,
    force: bool,
) -> SoundOutcome:
    """Keep a downloaded Flow Music song & metadata when fitting fails so retries cost 0."""
    raw_audio = vars(exc).get("complete_audio")
    complete_ext = vars(exc).get("complete_ext")
    del force
    if isinstance(raw_audio, bytes) and isinstance(complete_ext, str) and complete_ext:
        full_name = _is_safe_sibling_file(accepted_prov.full_file) or sound.full_file_name(
            complete_ext
        )
        full_target = path.parent / full_name
        if not full_target.exists():
            with contextlib.suppress(ConfigurationError):
                _write_atomically(full_target, raw_audio, charged="yes")
    attempt: dict[str, Any] = {**accepted_prov.payload(), "charged": exc.charged, "error": error}
    job = vars(exc).get("accepted_job")
    if job is not None:
        attempt["job"] = job
    return SoundOutcome(
        sound,
        path,
        "failed",
        error=error,
        failed_attempts=(attempt,),
        file_name=_prior_file(earlier),
    )


def _commit_staged_complete(
    out_dir: Path,
    full_part: Path | None,
    full_name: str | None,
    *,
    free: bool,
    report: SoundReport,
) -> str | None:
    if full_part is None or full_name is None:
        return None
    try:
        _rename(full_part, out_dir / full_name, free=free)
    except _NotPublishedError as exc:
        report.halted = exc.error
        return f"{exc.error.title}: {exc.error.detail}"
    return None


def _stage_complete_file(
    out_dir: Path,
    sound: Sound,
    made: Any,
    provenance: Provenance,
    *,
    free: bool,
) -> tuple[Path | None, str | None, ConfigurationError | None]:
    """Stage replacement complete bytes under an attempt-specific part name until cut commits."""
    if made.complete_audio is None or not made.complete_ext:
        return None, None, None
    full_name = _is_safe_sibling_file(provenance.full_file) or sound.full_file_name(
        made.complete_ext
    )
    full_target = out_dir / full_name
    tag = f"{datetime.now(UTC):%Y%m%dT%H%M%S}-{secrets.token_hex(3)}"
    full_part = out_dir / f"{full_target.stem}.{tag}{full_target.suffix}.part"
    try:
        _write_atomically(full_part, made.complete_audio, charged="no" if free else "yes")
    except ConfigurationError as exc:
        return None, None, exc
    return full_part, full_name, None


def _count_charge(report: SoundReport, sound: Sound, cost: Cost | None) -> None:
    """A stated charge adds to ``spent``; an unstated one is never replaced by its estimate."""
    if cost is None:
        report.unknown.append(sound.id)
    else:
        report.spent += cost.amount


def _default_generator(
    settings: Settings,
    *,
    profile: str | None = None,
    allow_public_clips: bool = False,
    should_stop: Callable[[], bool] = lambda: False,
) -> SoundGenerator:
    key = settings.elevenlabs_api_key
    return SourceRouterSoundGenerator(
        {
            "elevenlabs": ElevenLabsSoundGenerator(api_key=key.get_secret_value() if key else None),
            "flow-music": FlowMusicSoundGenerator(
                profile=profile,
                allow_public_clips=allow_public_clips,
                should_stop=should_stop,
            ),
            "openverse": OpenverseSoundGenerator(),
        }
    )


def _record_pending(report: SoundReport, sound: Sound, path: Path, attempt: dict[str, Any]) -> None:
    """Save *attempt* to the manifest before its ``.part`` file is renamed (``_resume_pending``).

    It is recorded among the failed attempts, so the earlier file's provenance stays put.
    """
    attempts = (*_earlier_attempts(report.previous.get(sound.id)), attempt)
    _write_manifest(report, SoundOutcome(sound, path, "pending", failed_attempts=attempts))


def _publish(
    path: Path, data: bytes, record: Callable[[Path], None], *, free: bool = False
) -> None:
    """Write ``<stem>.<attempt>.<suffix>.part`` (unique to this paid attempt), *record*, rename.

    The sound is paid for once it arrives, so no failing step drops paid bytes or overwrites
    an earlier attempt's: a failed write removes only its own file, and a failed rename leaves
    the bytes in the ``.part`` file. Generating again charges again.
    """
    attempt = f"{datetime.now(UTC):%Y%m%dT%H%M%S}-{secrets.token_hex(3)}"
    part = path.with_name(f"{path.stem}.{attempt}{path.suffix}.part")
    try:
        part.write_bytes(data)
    except OSError as exc:
        with contextlib.suppress(OSError):  # best effort: the write error is the one to report
            part.unlink(missing_ok=True)
        error = ConfigurationError(
            f"Could not write {part}; the sound was "
            + ("downloaded free of charge" if free else "charged")
            + " and was not saved.",
            charged="no" if free else "yes",
            remediation_hint="Free disk space or fix the folder's permissions"
            + ("." if free else "; generating the sound again is charged again."),
        )
        raise _NotPublishedError(error, None) from exc
    try:
        record(part)
    except ConfigurationError as exc:
        raise _NotPublishedError(exc, part) from exc
    _rename(part, path, free=free)


def _rename(part: Path, path: Path, *, free: bool = False) -> None:
    try:
        os.replace(part, path)
    except OSError as exc:
        error = ConfigurationError(
            f"Could not rename {part} to {path.name}; the "
            + ("free" if free else "paid")
            + f" sound is kept in {part}.",
            charged="no" if free else "yes",
            remediation_hint=(
                f"Close any program holding {path.name}, then rename {part.name} to "
                f"{path.name}; the next run keeps it with its provenance."
                + ("" if free else " Generating the sound again is charged again.")
            ),
        )
        raise _NotPublishedError(error, part) from exc


def _write_atomically(path: Path, data: bytes, *, charged: Literal["no", "yes"]) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    except OSError as exc:
        with contextlib.suppress(OSError):  # best effort: the write error is the one to report
            temporary.unlink(missing_ok=True)
        raise ConfigurationError(
            f"Could not write {path}.",
            charged=charged,
            remediation_hint="Free disk space or fix the folder's permissions.",
        ) from exc


def _read_manifest(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        sounds = json.loads(path.read_text(encoding="utf-8"))["sounds"]
        if not isinstance(sounds, dict):
            raise TypeError("sounds is not an object")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(
            f"The existing manifest {path} cannot be read.",
            charged="no",
            remediation_hint="Fix or remove manifest.json; it is rewritten after the run.",
        ) from exc
    return cast(dict[str, Any], sounds)


def _earlier_provenance(record: Any) -> Provenance | None:
    """The provenance a previous run recorded for a kept file, when it is intact."""
    if not isinstance(record, dict):
        return None
    entry = cast(dict[str, Any], record)
    try:
        names = Provenance.__dataclass_fields__
        fields: dict[str, Any] = {name: entry[name] for name in names if name in entry}
        cost: Any = fields["cost"]  # a missing required field is a KeyError or a TypeError
        fields["cost"] = None if cost is None else Cost(**cast(dict[str, Any], cost))
        return Provenance(**fields)
    except (KeyError, TypeError):
        return None


def _earlier_attempts(record: Any) -> tuple[dict[str, Any], ...]:
    """The failed paid attempts a previous run recorded for a sound."""
    if not isinstance(record, dict):
        return ()
    attempts: Any = cast(dict[str, Any], record).get("failed_attempts")
    if not isinstance(attempts, list):
        return ()
    entries = cast(list[Any], attempts)
    return tuple(cast(dict[str, Any], a) for a in entries if isinstance(a, dict))


def _earlier_previous_songs(record: Any) -> tuple[dict[str, Any], ...]:
    """Flat history of earlier songs replaced by ``--force`` (#2370)."""
    if not isinstance(record, dict):
        return ()
    raw: Any = cast(dict[str, Any], record).get("previous_songs")
    if not isinstance(raw, list):
        return ()
    return tuple(
        cast(dict[str, Any], item) for item in cast(list[Any], raw) if isinstance(item, dict)
    )


def _archive_previous(earlier: Any) -> tuple[dict[str, Any], ...]:
    """Append *earlier* (flat, no nested history/attempts) when ``--force`` replaces a song."""
    existing = _earlier_previous_songs(earlier)
    if not isinstance(earlier, dict) or _earlier_provenance(earlier) is None:
        return existing
    entry = cast(dict[str, Any], earlier)
    stripped = {k: v for k, v in entry.items() if k not in ("previous_songs", "failed_attempts")}
    return (*existing, stripped)


def _write_manifest(report: SoundReport, pending: SoundOutcome | None = None) -> None:
    previous = report.previous
    outcomes = report.outcomes if pending is None else [*report.outcomes, pending]
    sounds = {**previous, **{o.sound.id: _merged(o, previous.get(o.sound.id)) for o in outcomes}}
    body = {"plan": report.plan_file.name, "last_run_spent": report.spent, "sounds": sounds}
    data = json.dumps(body, indent=2).encode("utf-8")
    charged = "yes" if report.spent or report.unknown else "no"
    _write_atomically(report.out_dir / MANIFEST, data, charged=charged)


def _merged(outcome: SoundOutcome, earlier: Any) -> dict[str, Any]:
    """An outcome without provenance keeps the earlier record's: its file was not replaced.

    Failed attempts sit in ``failed_attempts``, never over that provenance; the outcome
    carries the whole list forward, so the earlier one is replaced.
    """
    record = outcome.record()
    if outcome.provenance is not None or not isinstance(earlier, dict):
        return record
    stale = ("error", "failed_attempts")
    kept = {k: v for k, v in cast(dict[str, Any], earlier).items() if k not in stale}
    return {**kept, **record}


def _progress_line(outcome: SoundOutcome) -> str:
    sound = outcome.sound
    line = f"{outcome.status:<7} {sound.file} ({sound.seconds:g} s)"
    cost = outcome.provenance.cost if outcome.provenance else None
    if outcome.status == "made" and cost is not None:
        line += f", {cost.amount} {cost.unit}"
    return line
