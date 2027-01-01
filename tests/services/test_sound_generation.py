"""The generate-sounds use case with a fake generator (#1797)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.errors import (
    ConfigurationError,
    CreditCapExceededError,
    GFlowError,
    NetworkError,
    ProviderCreditsError,
)
from gflow_cli.services.sound_generation import (
    generate_sounds,
    generate_sounds_until_cancelled,
    is_free_source,
    load_sound_plan,
)
from gflow_cli.services.sound_plan import Cost, Provenance, Sound
from gflow_cli.services.speech_ports import GeneratedSound


@dataclass
class FakeGenerator:
    """Charges 10 per second; ``fail`` maps a sound id to the error its request raises."""

    fail: dict[str, GFlowError] = field(default_factory=dict[str, GFlowError])
    report_cost: bool = True
    overcharge: int = 0  # added to the charge the reply reports, above the estimate
    variant: str = ""  # appended to the bytes, so two takes of one sound can differ
    source: str = "elevenlabs"
    made: list[str] = field(default_factory=list[str])

    def check(self, sound: Sound) -> None:
        if sound.seconds > 30:
            raise ConfigurationError(f"{sound.id}: too long", charged="no")

    def expected_cost(self, sound: Sound) -> int:
        return 0 if self.source == "openverse" else round(sound.seconds * 10)

    def generate(self, sound: Sound) -> GeneratedSound:
        if sound.id in self.fail:
            raise self.fail[sound.id]
        self.made.append(sound.id)
        return GeneratedSound(
            f"audio:{sound.id}{self.variant}".encode(),
            Provenance(
                source=self.source,
                prompt=sound.prompt,
                licence="terms",
                attribution="",
                cost=(
                    Cost(self.expected_cost(sound) + self.overcharge, "credits")
                    if self.report_cost
                    else None
                ),
                requested_seconds=sound.seconds,
                delivered_seconds=sound.seconds,
                public_url=None,
            ),
        )


def _write_plan(tmp_path: Path, *sounds: tuple[str, float], out: str = "sounds") -> Path:
    body = f'out = "{out}"\n' + "".join(
        f'[[sounds]]\nid = "{sid}"\nprompt = "{sid} sound"\nseconds = {secs}\n'
        for sid, secs in sounds
    )
    plan = tmp_path / "sounds.toml"
    plan.write_text(body, encoding="utf-8")
    return plan


def _statuses(report: Any) -> dict[str, str]:
    return {o.sound.id: o.status for o in report.outcomes}


def _manifest(plan: Path) -> dict[str, Any]:
    return json.loads((plan.parent / "sounds" / "manifest.json").read_text(encoding="utf-8"))


def test_every_sound_is_made_written_and_recorded(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    progress: list[str] = []
    report = generate_sounds(plan, generator=FakeGenerator(), progress=progress.append)
    assert _statuses(report) == {"door": "made", "wind": "made"}
    assert (tmp_path / "sounds" / "door.mp3").read_bytes() == b"audio:door"
    assert report.spent == 50
    assert report.halted is None
    assert len(progress) == 2 and "door" in progress[0]
    manifest = _manifest(plan)
    door = manifest["sounds"]["door"]
    assert door["status"] == "made"
    assert door["file"] == "door.mp3"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    assert door["requested_seconds"] == door["delivered_seconds"] == 2.0
    assert manifest["last_run_spent"] == 50
    assert not list((tmp_path / "sounds").glob("*.tmp"))


def test_only_a_made_sound_with_a_reported_cost_shows_a_cost_in_its_progress_line(
    tmp_path: Path,
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    made: list[str] = []
    generate_sounds(plan, generator=FakeGenerator(), progress=made.append)
    kept: list[str] = []
    generate_sounds(plan, generator=FakeGenerator(), progress=kept.append)
    unpriced: list[str] = []
    generate_sounds(
        plan, generator=FakeGenerator(report_cost=False), force=True, progress=unpriced.append
    )
    assert made == ["made    door.mp3 (2 s), 20 credits"]
    assert kept == ["kept    door.mp3 (2 s)"]
    assert unpriced == ["made    door.mp3 (2 s)"]


def test_an_existing_file_is_kept_with_its_earlier_record(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    generate_sounds(plan, generator=FakeGenerator())
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator)
    assert _statuses(report) == {"door": "kept", "wind": "kept"}
    assert generator.made == []
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}


def test_force_regenerates_an_existing_file(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    (tmp_path / "sounds").mkdir()
    (tmp_path / "sounds" / "door.mp3").write_bytes(b"old")
    report = generate_sounds(plan, generator=FakeGenerator(), force=True)
    assert _statuses(report) == {"door": "made"}
    assert (tmp_path / "sounds" / "door.mp3").read_bytes() == b"audio:door"


def test_a_dry_run_makes_no_request_and_writes_nothing(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, dry_run=True)
    assert _statuses(report) == {"door": "planned", "wind": "planned"}
    assert generator.made == []
    assert report.seconds == 5.0
    assert report.expected_cost == 50
    assert not (tmp_path / "sounds").exists()
    payload = report.payload()
    assert payload["status"] == "ok"
    assert payload["manifest"] is None
    assert payload["sounds"][0]["status"] == "planned"


def test_a_dry_run_still_checks_the_provider_limits(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("storm", 45))
    with pytest.raises(ConfigurationError, match="storm"):
        generate_sounds(plan, generator=FakeGenerator(), dry_run=True)


def test_provider_limits_are_checked_before_the_first_request(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("storm", 45))
    generator = FakeGenerator()
    with pytest.raises(ConfigurationError):
        generate_sounds(plan, generator=generator)
    assert generator.made == []


def test_the_cap_halts_before_the_request_that_would_exceed_it(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3), ("rain", 1))
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, max_credits=30)
    assert _statuses(report) == {"door": "made", "wind": "skipped", "rain": "skipped"}
    assert isinstance(report.halted, CreditCapExceededError)
    assert report.halted.quoted == 50
    assert report.halted.max_credits == 30
    assert generator.made == ["door"]
    assert report.payload()["status"] == "fail"
    assert _manifest(plan)["sounds"]["wind"]["status"] == "skipped"


def test_a_cap_equal_to_the_cost_lets_the_sound_through(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    report = generate_sounds(plan, generator=FakeGenerator(), max_credits=20)
    assert _statuses(report) == {"door": "made"}


def test_an_unknown_charge_under_a_cap_stops_the_run_before_the_next_request(
    tmp_path: Path,
) -> None:
    from gflow_cli.errors import exit_code_for

    plan = _write_plan(tmp_path, ("door", 2), ("wind", 1))
    generator = FakeGenerator(report_cost=False)
    report = generate_sounds(plan, generator=generator, max_credits=100)
    assert _statuses(report) == {"door": "made", "wind": "skipped"}
    assert generator.made == ["door"]
    assert isinstance(report.halted, CreditCapExceededError)
    assert exit_code_for(report.halted) == 45
    assert "door" in report.halted.detail and "unknown" in report.halted.detail
    assert report.spent == 0
    assert report.payload()["spent_is_lower_bound"] is True
    door = _manifest(plan)["sounds"]["door"]
    assert door["cost"] is None
    assert door["estimated_cost"] == 20
    assert (tmp_path / "sounds" / "door.mp3").read_bytes() == b"audio:door"


def test_an_unknown_charge_under_a_cap_does_not_stop_a_later_free_sound(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "sounds.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "door"\nprompt = "door sound"\nseconds = 2\n'
        '[[sounds]]\nid = "wind"\nprompt = "wind sound"\nseconds = 1\nsource = "openverse"\n',
        encoding="utf-8",
    )
    generator = FakeGenerator(report_cost=False)
    report = generate_sounds(plan, generator=generator, max_credits=100)
    assert _statuses(report) == {"door": "made", "wind": "made"}
    assert generator.made == ["door", "wind"]
    assert report.halted is None


def test_an_unknown_charge_without_a_cap_is_a_lower_bound_and_the_run_continues(
    tmp_path: Path,
) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 1))
    generator = FakeGenerator(report_cost=False)
    report = generate_sounds(plan, generator=generator)
    assert _statuses(report) == {"door": "made", "wind": "made"}
    assert report.halted is None
    assert report.spent == 0
    assert report.payload()["spent_is_lower_bound"] is True
    assert generate_sounds(plan, generator=FakeGenerator()).payload()["spent_is_lower_bound"] is (
        False
    )
    wind = _manifest(plan)["sounds"]["wind"]
    assert wind["status"] == "kept"
    assert wind["cost"] is None
    assert wind["estimated_cost"] == 10


@pytest.mark.parametrize(
    "error",
    [
        ConfigurationError("bad key", charged="no"),
        ProviderCreditsError("quota"),
        NetworkError("down", charged="maybe"),
    ],
)
def test_a_refusal_halts_the_run(tmp_path: Path, error: GFlowError) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3), ("rain", 1))
    generator = FakeGenerator(fail={"wind": error})
    report = generate_sounds(plan, generator=generator)
    assert _statuses(report) == {"door": "made", "wind": "failed", "rain": "skipped"}
    assert report.halted is error
    assert generator.made == ["door"]
    manifest = _manifest(plan)
    assert manifest["sounds"]["wind"]["status"] == "failed"
    assert manifest["sounds"]["wind"]["error"]


def test_a_free_library_miss_fails_that_sound_only(tmp_path: Path) -> None:
    plan = tmp_path / "sounds.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "wind"\nprompt = "a sentence nothing matches"\nseconds = 1\n'
        'source = "openverse"\n'
        '[[sounds]]\nid = "door"\nprompt = "door sound"\nseconds = 2\n',
        encoding="utf-8",
    )
    miss = ConfigurationError("wind: Openverse has no reusable sound", charged="no")
    generator = FakeGenerator(fail={"wind": miss})
    report = generate_sounds(plan, generator=generator)
    assert _statuses(report) == {"wind": "failed", "door": "made"}
    assert generator.made == ["door"]
    assert report.halted is miss  # the run still ends in error, after the later sounds ran


@pytest.mark.parametrize("source", [["openverse"], None, 3])
def test_a_source_that_is_not_text_is_not_free(source: object) -> None:
    assert is_free_source(source) is False


def test_a_free_library_network_failure_still_halts_the_run(tmp_path: Path) -> None:
    plan = tmp_path / "sounds.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "wind"\nprompt = "wind"\nseconds = 1\nsource = "openverse"\n'
        '[[sounds]]\nid = "door"\nprompt = "door sound"\nseconds = 2\n',
        encoding="utf-8",
    )
    down = NetworkError("Openverse could not be reached", charged="no")
    report = generate_sounds(plan, generator=FakeGenerator(fail={"wind": down}))
    assert _statuses(report) == {"wind": "failed", "door": "skipped"}
    assert report.halted is down


def test_records_of_sounds_outside_the_plan_are_preserved(tmp_path: Path) -> None:
    generate_sounds(_write_plan(tmp_path, ("door", 2)), generator=FakeGenerator())
    plan = _write_plan(tmp_path, ("wind", 3))
    generate_sounds(plan, generator=FakeGenerator())
    assert set(_manifest(plan)["sounds"]) == {"door", "wind"}


def test_a_corrupt_manifest_is_refused_rather_than_overwritten(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    (tmp_path / "sounds").mkdir()
    (tmp_path / "sounds" / "manifest.json").write_text("{not json", encoding="utf-8")
    generator = FakeGenerator()
    with pytest.raises(ConfigurationError, match="manifest"):
        generate_sounds(plan, generator=generator)
    assert generator.made == []


def test_an_output_folder_outside_the_plan_folder_is_refused(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), out="../elsewhere")
    with pytest.raises(ConfigurationError, match="inside the plan"):
        generate_sounds(plan, generator=FakeGenerator())


def test_a_failed_write_keeps_the_paid_bytes_and_records_the_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 1))

    real_replace = os.replace

    def refuse_sounds(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise PermissionError("locked by a media player")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", refuse_sounds)
    report = generate_sounds(plan, generator=FakeGenerator())
    assert _statuses(report) == {"door": "failed", "wind": "skipped"}
    (part,) = _parts(plan)
    assert part.read_bytes() == b"audio:door"
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    assert part.name in report.halted.detail
    hint = report.halted.remediation_hint or ""
    assert part.name in hint
    assert "run again" not in hint
    assert report.spent == 20
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    (attempt,) = door["failed_attempts"]
    assert attempt["cost"] == {"amount": 20, "unit": "credits"}
    assert attempt["prompt"] == "door sound"
    assert attempt["part"] == str(part)
    assert attempt["sha256"] == hashlib.sha256(b"audio:door").hexdigest()


def _refuse_mp3_renames(monkeypatch: pytest.MonkeyPatch) -> None:
    real_replace = os.replace

    def refuse(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise PermissionError("locked by a media player")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", refuse)


def test_a_forced_sound_whose_rename_fails_keeps_the_earlier_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator(overcharge=5), force=True)
    sounds = tmp_path / "sounds"
    assert (sounds / "door.mp3").read_bytes() == b"audio:door"
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    (attempt,) = door["failed_attempts"]
    assert attempt["cost"] == {"amount": 25, "unit": "credits"}
    assert attempt["part"] == str(_parts(plan)[0])


def test_a_failed_write_says_the_charged_sound_was_not_saved_and_removes_its_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    sounds = tmp_path / "sounds"
    real_write = Path.write_bytes

    def refuse_sound(self: Path, data: bytes) -> int:
        if self.name.endswith(".part"):
            raise OSError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse_sound)
    report = generate_sounds(plan, generator=FakeGenerator())
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    assert "was charged and was not saved" in report.halted.detail
    assert report.spent == 20
    assert not list(sounds.glob("*.part"))  # its own partial file is removed
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    (attempt,) = door["failed_attempts"]
    assert attempt["cost"] == {"amount": 20, "unit": "credits"}
    assert attempt["part"] is None


def test_a_failed_write_of_a_free_sound_says_nothing_was_charged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_write = Path.write_bytes

    def refuse_sound(self: Path, data: bytes) -> int:
        if self.name.endswith(".part"):
            raise OSError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse_sound)
    report = generate_sounds(plan, generator=FakeGenerator(source="openverse"))
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "no"
    assert "charged" not in report.halted.detail
    assert "charged" not in (report.halted.remediation_hint or "")


def test_a_paid_source_reporting_zero_cost_keeps_paid_wording_on_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 0.04))  # elevenlabs with round(0.4) = 0 cost
    real_write = Path.write_bytes

    def refuse_sound(self: Path, data: bytes) -> int:
        if self.name.endswith(".part"):
            raise OSError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse_sound)
    report = generate_sounds(plan, generator=FakeGenerator())
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    assert "was charged and was not saved" in report.halted.detail
    assert "charged again" in (report.halted.remediation_hint or "")


def test_resuming_a_pending_free_sound_whose_rename_fails_reports_not_charged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_replace = os.replace

    def die_before_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise RuntimeError("process killed")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", die_before_the_rename)
    with pytest.raises(RuntimeError):
        generate_sounds(plan, generator=FakeGenerator(source="openverse"))
    _refuse_mp3_renames(monkeypatch)
    report = generate_sounds(plan, generator=FakeGenerator(source="openverse"))
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "no"
    assert "free sound" in report.halted.detail
    assert "charged" not in (report.halted.remediation_hint or "")


def test_the_default_generator_reads_the_key_from_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk-from-env")
    config.reset_settings()
    try:
        captured: dict[str, Any] = {}

        def spy(**kwargs: Any) -> FakeGenerator:
            captured.update(kwargs)
            return FakeGenerator()

        monkeypatch.setattr("gflow_cli.services.sound_generation.ElevenLabsSoundGenerator", spy)
        generate_sounds(_write_plan(tmp_path, ("door", 2)))
        assert captured == {"api_key": "sk-from-env"}
    finally:
        config.reset_settings()


@pytest.mark.parametrize(
    ("content", "fragment"),
    [("not = = toml", "TOML"), (None, "Could not read")],
)
def test_an_unreadable_plan_is_a_configuration_error(
    tmp_path: Path, content: str | None, fragment: str
) -> None:
    plan = tmp_path / "plan.toml"
    if content is not None:
        plan.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigurationError, match=fragment):
        load_sound_plan(plan)


def test_a_plan_saved_with_a_byte_order_mark_is_read(tmp_path: Path) -> None:
    plan = tmp_path / "plan.toml"
    plan.write_bytes(b'\xef\xbb\xbf[[sounds]]\nid = "door"\nprompt = "door"\nseconds = 2\n')
    assert load_sound_plan(plan).sounds[0].id == "door"


def test_an_existing_file_after_a_halt_is_kept_with_its_record(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    generate_sounds(plan, generator=FakeGenerator())
    (tmp_path / "sounds" / "door.mp3").unlink()
    halting = FakeGenerator(fail={"door": NetworkError("down", charged="maybe")})
    report = generate_sounds(plan, generator=halting)
    assert _statuses(report) == {"door": "failed", "wind": "kept"}
    wind = _manifest(plan)["sounds"]["wind"]
    assert wind["status"] == "kept"
    assert wind["cost"] == {"amount": 30, "unit": "credits"}


def test_a_forced_sound_that_fails_keeps_its_earlier_record(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    failing = FakeGenerator(fail={"door": NetworkError("down", charged="maybe")})
    generate_sounds(plan, generator=failing, force=True)
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    assert door["error"]
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    assert door["prompt"] == "door sound"


def test_the_manifest_is_written_after_every_sound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    generator = FakeGenerator()
    real_generate = generator.generate

    def die_on_wind(sound: Sound) -> GeneratedSound:
        if sound.id == "wind":
            raise RuntimeError("process killed")
        return real_generate(sound)

    monkeypatch.setattr(generator, "generate", die_on_wind)
    with pytest.raises(RuntimeError):
        generate_sounds(plan, generator=generator)
    assert _manifest(plan)["sounds"]["door"]["status"] == "made"


def test_the_manifest_names_the_last_runs_spend(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    manifest = _manifest(plan)
    assert manifest["last_run_spent"] == 20
    assert "spent" not in manifest


def test_an_output_folder_that_is_a_file_is_a_configuration_error(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    (tmp_path / "sounds").write_text("not a folder", encoding="utf-8")
    generator = FakeGenerator()
    with pytest.raises(ConfigurationError, match="output folder"):
        generate_sounds(plan, generator=generator)
    assert generator.made == []


def test_a_dry_run_over_the_cap_fails_as_the_run_would(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3))
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, dry_run=True, max_credits=30)
    assert _statuses(report) == {"door": "planned", "wind": "skipped"}
    assert isinstance(report.halted, CreditCapExceededError)
    assert report.halted.quoted == 50
    assert generator.made == []


def test_a_charge_above_the_estimate_that_passes_the_cap_halts_the_run(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 1))
    generator = FakeGenerator(overcharge=20)
    report = generate_sounds(plan, generator=generator, max_credits=30)
    assert _statuses(report) == {"door": "made", "wind": "skipped"}
    assert report.spent == 40
    assert isinstance(report.halted, CreditCapExceededError)
    assert report.halted.quoted == 40
    assert generator.made == ["door"]


def test_every_sound_outside_the_provider_limits_is_reported_at_once(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("storm", 45), ("door", 2), ("flood", 50))
    generator = FakeGenerator()
    with pytest.raises(ConfigurationError) as caught:
        generate_sounds(plan, generator=generator)
    assert "storm" in caught.value.detail
    assert "flood" in caught.value.detail
    assert caught.value.charged == "no"
    assert generator.made == []


def test_a_stop_after_the_first_sound_makes_no_further_request(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 3), ("rain", 1))
    generator = FakeGenerator()
    report = generate_sounds(
        plan, generator=generator, should_stop=lambda: len(generator.made) >= 1
    )
    assert generator.made == ["door"]
    assert _statuses(report) == {"door": "made", "wind": "skipped", "rain": "skipped"}
    manifest = _manifest(plan)
    assert manifest["sounds"]["door"]["status"] == "made"
    assert manifest["sounds"]["rain"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_a_cancelled_run_is_stopped_and_finishes_before_the_cancel_returns() -> None:
    started, seen = threading.Event(), threading.Event()

    def run(plan_file: Path, *, should_stop: Any) -> None:
        started.set()
        while not should_stop():
            threading.Event().wait(0.01)
        seen.set()

    task = asyncio.ensure_future(generate_sounds_until_cancelled(run, Path("plan.toml")))
    await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen.is_set()


def test_a_second_run_on_the_same_output_folder_fails_fast(tmp_path: Path) -> None:
    from gflow_cli.services.run_lock import run_lock

    plan = _write_plan(tmp_path, ("door", 2))
    (tmp_path / "sounds").mkdir()
    generator = FakeGenerator()
    with run_lock(tmp_path / "sounds" / "manifest.json", "another run"):
        with pytest.raises(ConfigurationError, match="already running"):
            generate_sounds(plan, generator=generator)
    assert generator.made == []


def _parts(plan: Path) -> list[Path]:
    return sorted((plan.parent / "sounds").glob("door.*.mp3.part"))


def test_a_second_failed_attempt_never_overwrites_the_first_paid_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    generate_sounds(plan, generator=FakeGenerator())
    parts = _parts(plan)
    assert len(parts) == 2
    attempts = _manifest(plan)["sounds"]["door"]["failed_attempts"]
    assert sorted(a["part"] for a in attempts) == [str(p) for p in parts]


def test_failed_attempts_are_carried_by_every_outcome_until_the_sound_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    generate_sounds(plan, generator=FakeGenerator(), should_stop=lambda: True)
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "skipped"
    assert [a["cost"]["amount"] for a in door["failed_attempts"]] == [20]
    generate_sounds(
        plan, generator=FakeGenerator(fail={"door": NetworkError("down", charged="maybe")})
    )
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    assert [a["cost"]["amount"] for a in door["failed_attempts"]] == [20]
    generate_sounds(plan, generator=FakeGenerator())
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "made"
    assert "failed_attempts" not in door


def test_two_failed_paid_attempts_are_both_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    report = generate_sounds(plan, generator=FakeGenerator(overcharge=5))
    amounts = [a["cost"]["amount"] for a in _manifest(plan)["sounds"]["door"]["failed_attempts"]]
    assert amounts == [20, 25]
    assert [a["cost"]["amount"] for a in report.outcomes[0].record()["failed_attempts"]] == [
        20,
        25,
    ]


def test_a_renamed_part_is_kept_with_its_provenance_and_not_charged_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    (part,) = _parts(plan)
    part.rename(tmp_path / "sounds" / "door.mp3")
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator)
    assert generator.made == []
    assert report.spent == 0
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    assert door["prompt"] == "door sound"
    assert "failed_attempts" not in door


def test_a_file_matching_two_renamed_attempts_adopts_neither(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    generate_sounds(plan, generator=FakeGenerator(overcharge=5))
    monkeypatch.undo()
    first, second = (a["part"] for a in _manifest(plan)["sounds"]["door"]["failed_attempts"])
    Path(first).unlink()  # both attempts hold the same bytes, so the file is ambiguous
    Path(second).rename(tmp_path / "sounds" / "door.mp3")
    generate_sounds(plan, generator=FakeGenerator())
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert "cost" not in door
    assert [a["part"] for a in door["failed_attempts"]] == [first, second]


def test_a_forced_rerun_whose_part_still_exists_keeps_the_earlier_provenance_and_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator(overcharge=5), force=True)
    monkeypatch.undo()
    (part,) = _parts(plan)  # same bytes as door.mp3, but the user renamed nothing
    generator = FakeGenerator()
    generate_sounds(plan, generator=generator)
    assert generator.made == []
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    (attempt,) = door["failed_attempts"]
    assert attempt["cost"] == {"amount": 25, "unit": "credits"}
    assert attempt["part"] == str(part)


def test_a_part_renamed_after_a_forced_rerun_replaces_the_earlier_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator(overcharge=5, variant=" take 2"), force=True)
    monkeypatch.undo()
    (part,) = _parts(plan)
    os.replace(part, tmp_path / "sounds" / "door.mp3")
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator)
    assert generator.made == []
    assert report.spent == 0
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 25, "unit": "credits"}
    assert "failed_attempts" not in door


def test_a_deleted_part_whose_bytes_match_no_file_stays_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    (part,) = _parts(plan)
    part.unlink()
    (tmp_path / "sounds" / "door.mp3").write_bytes(b"a sound the user made")
    report = generate_sounds(plan, generator=FakeGenerator())
    assert report.outcomes[0].provenance is None
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert "cost" not in door
    (attempt,) = door["failed_attempts"]
    assert attempt["part"] == str(part)


@pytest.mark.parametrize("force", [False, True])
def test_a_folder_at_a_sounds_path_is_refused_before_any_request(
    tmp_path: Path, force: bool
) -> None:
    plan = _write_plan(tmp_path, ("door", 2), ("wind", 1))
    (tmp_path / "sounds" / "door.mp3").mkdir(parents=True)
    generator = FakeGenerator()
    with pytest.raises(ConfigurationError, match=r"door\.mp3") as caught:
        generate_sounds(plan, generator=generator, force=force)
    assert caught.value.charged == "no"
    assert generator.made == []


def test_a_cap_halt_after_a_charge_reports_the_sound_as_charged(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    report = generate_sounds(plan, generator=FakeGenerator(overcharge=20), max_credits=30)
    assert isinstance(report.halted, CreditCapExceededError)
    assert report.halted.charged == "yes"
    assert report.halted.next_action == "reconcile"


def test_a_failed_cleanup_does_not_hide_the_charged_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_write = Path.write_bytes

    def refuse_part(self: Path, data: bytes) -> int:
        if self.name.endswith(".part"):
            raise OSError("disk full")
        return real_write(self, data)

    def refuse_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr(Path, "write_bytes", refuse_part)
    monkeypatch.setattr(Path, "unlink", refuse_unlink)
    report = generate_sounds(plan, generator=FakeGenerator())
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    (attempt,) = _manifest(plan)["sounds"]["door"]["failed_attempts"]
    assert attempt["cost"] == {"amount": 20, "unit": "credits"}


def test_a_failed_manifest_cleanup_still_raises_the_typed_write_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))

    def refuse_replace(source: Path, target: Path) -> None:
        raise PermissionError("locked")

    def refuse_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("held open")

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", refuse_replace)
    monkeypatch.setattr(Path, "unlink", refuse_unlink)
    with pytest.raises(ConfigurationError, match="Could not write"):
        generate_sounds(plan, generator=FakeGenerator())


def _assert_repaired_without_a_request(plan: Path) -> None:
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator)
    assert generator.made == []
    assert report.spent == 0
    assert (plan.parent / "sounds" / "door.mp3").read_bytes() == b"audio:door"
    assert _parts(plan) == []
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    assert "failed_attempts" not in door


def test_a_pending_manifest_write_failure_leaves_paid_bytes_unpublished_and_records_the_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_replace = os.replace
    failed = False

    def refuse_the_first_manifest_write(source: Path, target: Path) -> None:
        nonlocal failed
        if Path(target).name == "manifest.json" and not failed:
            failed = True
            raise PermissionError("manifest locked")
        real_replace(source, target)

    monkeypatch.setattr(
        "gflow_cli.services.sound_generation.os.replace", refuse_the_first_manifest_write
    )
    report = generate_sounds(plan, generator=FakeGenerator())
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    assert not (tmp_path / "sounds" / "door.mp3").exists()
    (part,) = _parts(plan)
    assert part.read_bytes() == b"audio:door"
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "failed"
    assert door["failed_attempts"][0]["part"] == str(part)
    assert door["failed_attempts"][0]["cost"] == {"amount": 20, "unit": "credits"}


def test_a_forced_rerun_after_a_lost_final_record_keeps_the_published_sound_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_replace = os.replace
    writes = 0

    def refuse_the_final_manifest_write(source: Path, target: Path) -> None:
        nonlocal writes
        if Path(target).name == "manifest.json":
            writes += 1
            if writes == 2:  # the pending record landed and the sound was renamed
                raise PermissionError("manifest locked")
        real_replace(source, target)

    monkeypatch.setattr(
        "gflow_cli.services.sound_generation.os.replace", refuse_the_final_manifest_write
    )
    with pytest.raises(ConfigurationError):
        generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    assert _manifest(plan)["sounds"]["door"]["status"] == "pending"
    assert _parts(plan) == []

    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, force=True)

    assert generator.made == []
    assert report.spent == 0
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    assert "failed_attempts" not in door


def test_a_lost_pending_part_with_the_kept_sounds_bytes_is_not_taken_for_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())  # door.mp3, 20 credits
    real_replace = os.replace

    def die_before_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise RuntimeError("process killed")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", die_before_the_rename)
    with pytest.raises(RuntimeError):  # the same bytes again, charged 25
        generate_sounds(plan, generator=FakeGenerator(overcharge=5), force=True)
    monkeypatch.undo()
    (part,) = _parts(plan)
    part.unlink()  # the rename never happened, but the file holds equal bytes

    generator = FakeGenerator()
    generate_sounds(plan, generator=generator)

    assert generator.made == []
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == {"amount": 20, "unit": "credits"}
    (attempt,) = door["failed_attempts"]
    assert attempt["cost"] == {"amount": 25, "unit": "credits"}


def test_a_forced_run_whose_pending_write_fails_leaves_the_existing_sound_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    generate_sounds(plan, generator=FakeGenerator())
    existing = tmp_path / "sounds" / "door.mp3"
    existing.write_bytes(b"the sound the user kept")
    real_replace = os.replace
    failed = False

    def refuse_the_pending_write(source: Path, target: Path) -> None:
        nonlocal failed
        if Path(target).name == "manifest.json" and not failed:
            failed = True
            raise PermissionError("manifest locked")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", refuse_the_pending_write)
    report = generate_sounds(plan, generator=FakeGenerator(), force=True)
    assert isinstance(report.halted, ConfigurationError)
    assert report.halted.charged == "yes"
    assert existing.read_bytes() == b"the sound the user kept"
    (part,) = _parts(plan)
    assert part.read_bytes() == b"audio:door"


def test_a_run_killed_before_the_rename_has_its_pending_part_published_by_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_replace = os.replace

    def die_before_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise RuntimeError("process killed")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", die_before_the_rename)
    with pytest.raises(RuntimeError):
        generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    assert len(_parts(plan)) == 1
    _assert_repaired_without_a_request(plan)


def test_a_pending_part_that_still_cannot_be_renamed_stays_recorded_and_is_not_sent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    real_replace = os.replace

    def refuse_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise PermissionError("door.mp3 is open in a media player")
        real_replace(source, target)

    def die_before_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise RuntimeError("process killed")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", die_before_the_rename)
    with pytest.raises(RuntimeError):
        generate_sounds(plan, generator=FakeGenerator())
    [part] = _parts(plan)
    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", refuse_the_rename)
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, force=True)
    assert generator.made == []
    assert report.halted is not None
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "pending"
    assert [a["part"] for a in door["failed_attempts"]] == [str(part)]
    monkeypatch.undo()
    _assert_repaired_without_a_request(plan)


def test_resuming_a_pending_attempt_keeps_its_provenance_when_an_older_match_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    _refuse_mp3_renames(monkeypatch)
    generate_sounds(plan, generator=FakeGenerator())
    generate_sounds(plan, generator=FakeGenerator(overcharge=5), force=True)
    attempts = _manifest(plan)["sounds"]["door"]["failed_attempts"]
    first, pending = attempts
    Path(first["part"]).unlink()
    record = _manifest(plan)
    record["sounds"]["door"]["status"] = "pending"
    (tmp_path / "sounds" / "manifest.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.undo()

    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator)

    assert generator.made == []
    assert report.spent == 0
    door = _manifest(plan)["sounds"]["door"]
    assert door["status"] == "kept"
    assert door["cost"] == pending["cost"] == {"amount": 25, "unit": "credits"}
    assert [attempt["part"] for attempt in door["failed_attempts"]] == [first["part"]]

    generate_sounds(plan, generator=FakeGenerator())  # the older equal-bytes attempt stays one
    door = _manifest(plan)["sounds"]["door"]
    assert door["cost"] == {"amount": 25, "unit": "credits"}
    assert [attempt["part"] for attempt in door["failed_attempts"]] == [first["part"]]


def _kill_before_the_rename(plan: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    real_replace = os.replace

    def die_before_the_rename(source: Path, target: Path) -> None:
        if Path(target).suffix == ".mp3":
            raise RuntimeError("process killed")
        real_replace(source, target)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", die_before_the_rename)
    with pytest.raises(RuntimeError):
        generate_sounds(plan, generator=FakeGenerator())
    monkeypatch.undo()
    [part] = _parts(plan)
    return part


def test_a_dry_run_reports_a_pending_sound_as_kept_and_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    part = _kill_before_the_rename(plan, monkeypatch)
    generator = FakeGenerator()
    report = generate_sounds(plan, generator=generator, dry_run=True)
    assert generator.made == []
    assert _parts(plan) == [part]
    assert not (tmp_path / "sounds" / "door.mp3").exists()
    assert [o.status for o in report.outcomes] == ["kept"]
    assert report.expected_cost == 0


def test_a_pending_record_naming_a_sibling_sound_moves_nothing(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    sibling = sounds / "window.mp3"
    sibling.write_bytes(b"window")
    digest = hashlib.sha256(b"window").hexdigest()
    record = {"id": "door", "file": "door.mp3", "status": "pending"}
    record["failed_attempts"] = [{"part": str(sibling), "sha256": digest}]  # type: ignore[assignment]
    manifest = {"plan": "sounds.toml", "sounds": {"door": record}}
    (sounds / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    generate_sounds(plan, generator=FakeGenerator())
    assert sibling.read_bytes() == b"window"
    assert (sounds / "door.mp3").read_bytes() == b"audio:door"


def test_a_pending_record_naming_a_folder_elsewhere_moves_nothing(tmp_path: Path) -> None:
    plan = _write_plan(tmp_path, ("door", 2))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "sounds").mkdir()
    record = {"id": "door", "file": "door.mp3", "status": "pending"}
    record["failed_attempts"] = [{"part": str(elsewhere)}]  # type: ignore[assignment]
    manifest = {"plan": "sounds.toml", "sounds": {"door": record}}
    (tmp_path / "sounds" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    report = generate_sounds(plan, generator=FakeGenerator())
    assert elsewhere.is_dir()
    assert report.halted is None
    assert _manifest(plan)["sounds"]["door"]["status"] == "made"


def _make_tiny_wav(seconds: float = 3.0, freq: float = 220.0) -> bytes:
    import io
    import math
    import struct
    import wave

    rate = 48_000
    n_frames = max(1, round(seconds * rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        frames = bytearray()
        for i in range(n_frames):
            sample = int(8000 * math.sin(2 * math.pi * freq * i / rate))
            frames.extend(struct.pack("<hh", sample, sample))
        wav.writeframes(bytes(frames))
    return buf.getvalue()


@dataclass
class _FakeFlowMusicComplete:
    complete_bytes: bytes
    made: list[str] = field(default_factory=list[str])
    restored: list[str] = field(default_factory=list[str])
    restore_error: GFlowError | None = None
    version: int = 1

    def check(self, sound: Sound) -> None:
        del sound

    def expected_cost(self, sound: Sound) -> int:
        del sound
        return 5

    def generate(self, sound: Sound) -> GeneratedSound:
        from gflow_cli.services.sound_generators._audio_fit import fit_audio_with_duration

        self.made.append(f"{sound.id}:v{self.version}")
        trimmed, delivered, full_s = fit_audio_with_duration(
            self.complete_bytes,
            sound.seconds,
            start_seconds=sound.start,
            output_format=sound.effective_format,
            charged="no",
        )
        full_name = sound.full_file_name("wav")
        sha = hashlib.sha256(self.complete_bytes).hexdigest()
        return GeneratedSound(
            trimmed,
            Provenance(
                source="flow-music",
                prompt=sound.prompt,
                licence="terms",
                attribution="",
                cost=Cost(5, "credits"),
                requested_seconds=sound.seconds,
                delivered_seconds=delivered,
                public_url=f"https://media.flowmusic.app/clips/c{self.version}.wav",
                clip_id=f"c{self.version}",
                audio_url=f"https://media.flowmusic.app/clips/c{self.version}.wav",
                wav_url=f"https://media.flowmusic.app/clips/c{self.version}.wav",
                full_file=full_name,
                full_duration_seconds=full_s,
                full_sha256=sha,
                model="Lyria 4",
                generated_at="2027-01-01T00:00:00Z",
                start=sound.start,
            ),
            complete_audio=self.complete_bytes,
            complete_ext="wav",
        )

    def restore_complete_audio(
        self, sound: Sound, earlier: dict[str, Any]
    ) -> tuple[bytes, str, dict[str, Any]]:
        self.restored.append(sound.id)
        if self.restore_error is not None:
            raise self.restore_error
        return self.complete_bytes, "wav", {}


def _write_music_plan(
    tmp_path: Path, *, seconds: float = 1.0, start: float = 0.0, fmt: str | None = None
) -> Path:
    extra = f'format = "{fmt}"\n' if fmt is not None else ""
    plan = tmp_path / "music.toml"
    plan.write_text(
        'out = "sounds"\n'
        "[[sounds]]\n"
        'id = "cue"\n'
        'prompt = "felt piano"\n'
        f"seconds = {seconds}\n"
        f"start = {start}\n"
        'source = "flow-music"\n'
        f"{extra}",
        encoding="utf-8",
    )
    return plan


def test_flow_music_saves_complete_song_recuts_for_zero_and_archives_force(tmp_path: Path) -> None:
    wav = _make_tiny_wav(3.0)
    gen = _FakeFlowMusicComplete(wav)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0)
    r1 = generate_sounds(plan, generator=gen)
    assert _statuses(r1) == {"cue": "made"}
    assert r1.spent == 5
    sounds_dir = tmp_path / "sounds"
    assert (sounds_dir / "cue.mp3").is_file()
    assert (sounds_dir / "cue.full.wav").read_bytes() == wav
    m1 = _manifest(plan)["sounds"]["cue"]
    assert m1["full_sha256"] == hashlib.sha256(wav).hexdigest()
    assert m1["clip_id"] == "c1"

    # Re-cut with changed start & format="wav": 0 credits, zero generation requests.
    plan2 = _write_music_plan(tmp_path, seconds=1.0, start=0.5, fmt="wav")
    r2 = generate_sounds(plan2, generator=gen)
    assert _statuses(r2) == {"cue": "kept"}
    assert r2.spent == 0
    assert gen.made == ["cue:v1"]
    assert (sounds_dir / "cue.wav").is_file()
    m2 = _manifest(plan2)["sounds"]["cue"]
    assert m2["start"] == 0.5
    assert m2["file"] == "cue.wav"

    # Multiple --force runs keep flat previous_songs (no nested previous_songs).
    gen.version = 2
    r3 = generate_sounds(plan2, generator=gen, force=True)
    assert _statuses(r3) == {"cue": "made"}
    m3 = _manifest(plan2)["sounds"]["cue"]
    assert m3["clip_id"] == "c2"
    assert [p["clip_id"] for p in m3["previous_songs"]] == ["c1"]
    assert "previous_songs" not in m3["previous_songs"][0]

    gen.version = 3
    generate_sounds(plan2, generator=gen, force=True)
    m4 = _manifest(plan2)["sounds"]["cue"]
    assert [p["clip_id"] for p in m4["previous_songs"]] == ["c1", "c2"]
    assert all("previous_songs" not in p for p in m4["previous_songs"])


def test_flow_music_restores_deleted_complete_file_and_stops_when_missing_remotely(
    tmp_path: Path,
) -> None:
    wav = _make_tiny_wav(2.0)
    gen = _FakeFlowMusicComplete(wav)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0)
    generate_sounds(plan, generator=gen)
    full_path = tmp_path / "sounds" / "cue.full.wav"
    expected_sha = hashlib.sha256(wav).hexdigest()
    full_path.unlink()

    # Deleted locally -> restored for 0 credits, matching SHA-256.
    r_restore = generate_sounds(plan, generator=gen)
    assert _statuses(r_restore) == {"cue": "kept"}
    assert r_restore.spent == 0
    assert gen.made == ["cue:v1"]
    assert gen.restored == ["cue"]
    assert hashlib.sha256(full_path.read_bytes()).hexdigest() == expected_sha

    # Missing both locally and remotely -> typed error charged="no", NEVER regenerates.
    full_path.unlink()
    gen.restore_error = ConfigurationError(
        "cue: missing remotely", charged="no", next_action="fix_input"
    )
    r_miss = generate_sounds(plan, generator=gen)
    assert _statuses(r_miss) == {"cue": "failed"}
    assert r_miss.spent == 0
    assert gen.made == ["cue:v1"]
    assert isinstance(r_miss.halted, ConfigurationError)
    assert r_miss.halted.charged == "no"
    assert r_miss.halted.next_action == "fix_input"


def test_legacy_flow_music_manifest_loads_and_restores_from_public_url(tmp_path: Path) -> None:
    wav = _make_tiny_wav(2.0)
    gen = _FakeFlowMusicComplete(wav)
    sounds_dir = tmp_path / "sounds"
    sounds_dir.mkdir()
    legacy_manifest = {
        "plan": "music.toml",
        "last_run_spent": 5,
        "sounds": {
            "cue": {
                "id": "cue",
                "file": "cue.mp3",
                "status": "made",
                "source": "flow-music",
                "prompt": "felt piano",
                "licence": "terms",
                "attribution": "",
                "cost": {"amount": 5, "unit": "credits"},
                "requested_seconds": 1.0,
                "delivered_seconds": 1.0,
                "public_url": "https://media.flowmusic.app/clips/legacy.wav",
            }
        },
    }
    (sounds_dir / "manifest.json").write_text(json.dumps(legacy_manifest), encoding="utf-8")
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.2)
    report = generate_sounds(plan, generator=gen)
    assert _statuses(report) == {"cue": "kept"}
    assert report.spent == 0
    assert gen.made == []
    assert gen.restored == ["cue"]
    assert (sounds_dir / "cue.full.wav").read_bytes() == wav
    assert (sounds_dir / "cue.mp3").is_file()
    updated = _manifest(plan)["sounds"]["cue"]
    assert updated["full_file"] == "cue.full.wav"
    assert updated["full_sha256"] == hashlib.sha256(wav).hexdigest()


def test_flow_music_reuse_preserves_failed_attempts_and_prior_file_on_failure(
    tmp_path: Path,
) -> None:
    wav = _make_tiny_wav(2.0)
    gen = _FakeFlowMusicComplete(wav)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    generate_sounds(plan, generator=gen)

    # Inject a prior failed attempt into the manifest.
    manifest_path = tmp_path / "sounds" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sounds"]["cue"]["failed_attempts"] = [{"job": "old-job", "error": "boom"}]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    # Successful re-cut preserves failed_attempts.
    plan2 = _write_music_plan(tmp_path, seconds=1.0, start=0.4, fmt="mp3")
    generate_sounds(plan2, generator=gen)
    m2 = _manifest(plan2)["sounds"]["cue"]
    assert m2["failed_attempts"] == [{"job": "old-job", "error": "boom"}]
    assert m2["file"] == "cue.mp3"

    # Failed re-cut back to WAV with out-of-range start preserves prior cut filename ("cue.mp3").
    plan3 = _write_music_plan(tmp_path, seconds=1.0, start=99.0, fmt="wav")
    r3 = generate_sounds(plan3, generator=gen)
    assert _statuses(r3) == {"cue": "failed"}
    m3 = _manifest(plan3)["sounds"]["cue"]
    assert m3["file"] == "cue.mp3"
    assert m3["start"] == 0.4
    assert m3["failed_attempts"] == [{"job": "old-job", "error": "boom"}]


def test_flow_music_local_recut_skips_when_stopped(tmp_path: Path) -> None:
    wav = _make_tiny_wav(2.0)
    gen = _FakeFlowMusicComplete(wav)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0)
    generate_sounds(plan, generator=gen)
    plan2 = _write_music_plan(tmp_path, seconds=1.0, start=0.5)
    report = generate_sounds(plan2, generator=gen, should_stop=lambda: True)
    assert _statuses(report) == {"cue": "skipped"}
    assert _manifest(plan2)["sounds"]["cue"]["start"] == 0.0


def test_flow_music_collision_between_cut_and_complete_is_refused(tmp_path: Path) -> None:
    plan = tmp_path / "collide.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "cue"\nprompt = "a"\nseconds = 1\nsource = "flow-music"\n'
        'format = "wav"\n'
        '[[sounds]]\nid = "cue.full"\nprompt = "b"\nseconds = 1\nsource = "flow-music"\n'
        'format = "wav"\n',
        encoding="utf-8",
    )
    gen = _FakeFlowMusicComplete(_make_tiny_wav(2.0))
    with pytest.raises(ConfigurationError, match="collides") as caught:
        generate_sounds(plan, generator=gen)
    assert caught.value.charged == "no"
    assert gen.made == []


def test_flow_music_failed_force_publish_keeps_prior_complete_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav_a = _make_tiny_wav(2.0, freq=220.0)
    wav_b = _make_tiny_wav(2.0, freq=440.0)
    gen = _FakeFlowMusicComplete(wav_a)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    generate_sounds(plan, generator=gen)
    full_path = tmp_path / "sounds" / "cue.full.wav"
    assert full_path.read_bytes() == wav_a

    # Fail replacing the cut file during forced replacement.
    real_replace = os.replace

    def fail_cut(src: Path, dst: Path) -> None:
        if Path(dst).name == "cue.wav":
            raise PermissionError("locked")
        real_replace(src, dst)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", fail_cut)
    gen.complete_bytes = wav_b
    gen.version = 2
    report = generate_sounds(plan, generator=gen, force=True)
    assert _statuses(report) == {"cue": "failed"}
    assert full_path.read_bytes() == wav_a
    assert _manifest(plan)["sounds"]["cue"]["clip_id"] == "c1"


def test_flow_music_failed_complete_save_recovers_without_regenerating(tmp_path: Path) -> None:
    wav = _make_tiny_wav(2.0)
    gen = _FakeFlowMusicComplete(wav)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    sounds_dir = tmp_path / "sounds"
    sounds_dir.mkdir()
    # Force staging failure via a colliding directory name or patch _stage_complete_file.
    import gflow_cli.services.sound_generation as sg

    real_stage = sg._stage_complete_file

    def fail_stage(*_a: Any, **_kw: Any) -> Any:
        return None, None, ConfigurationError("disk full", charged="yes")

    sg._stage_complete_file = fail_stage  # type: ignore[assignment]
    try:
        r1 = generate_sounds(plan, generator=gen)
    finally:
        sg._stage_complete_file = real_stage  # type: ignore[assignment]
    assert _statuses(r1) == {"cue": "failed"}
    assert gen.made == ["cue:v1"]
    m1 = _manifest(plan)["sounds"]["cue"]
    assert "clip_id" not in m1
    assert m1["failed_attempts"][0]["clip_id"] == "c1"

    # Next run recovers from failed_attempts for 0 credits instead of regenerating.
    r2 = generate_sounds(plan, generator=gen)
    assert _statuses(r2) == {"cue": "kept"}
    assert gen.made == ["cue:v1"]
    assert gen.restored == ["cue"]
    m2 = _manifest(plan)["sounds"]["cue"]
    assert m2["clip_id"] == "c1"
    assert "failed_attempts" not in m2


def test_flow_music_failed_force_stage_preserves_active_song_provenance(tmp_path: Path) -> None:
    wav_a = _make_tiny_wav(2.0, freq=220.0)
    wav_b = _make_tiny_wav(2.0, freq=440.0)
    gen = _FakeFlowMusicComplete(wav_a)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    generate_sounds(plan, generator=gen)
    full_path = tmp_path / "sounds" / "cue.full.wav"

    import gflow_cli.services.sound_generation as sg

    real_stage = sg._stage_complete_file

    def fail_stage(*_a: Any, **_kw: Any) -> Any:
        return None, None, ConfigurationError("disk full", charged="yes")

    gen.complete_bytes = wav_b
    gen.version = 2
    sg._stage_complete_file = fail_stage  # type: ignore[assignment]
    try:
        r2 = generate_sounds(plan, generator=gen, force=True)
    finally:
        sg._stage_complete_file = real_stage  # type: ignore[assignment]
    assert _statuses(r2) == {"cue": "failed"}
    assert full_path.read_bytes() == wav_a
    m2 = _manifest(plan)["sounds"]["cue"]
    assert m2["clip_id"] == "c1"
    assert m2["failed_attempts"][0]["clip_id"] == "c2"


def test_flow_music_failed_complete_rename_stays_pending_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav_a = _make_tiny_wav(2.0, freq=220.0)
    wav_b = _make_tiny_wav(2.0, freq=440.0)
    gen = _FakeFlowMusicComplete(wav_a)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    generate_sounds(plan, generator=gen)
    full_path = tmp_path / "sounds" / "cue.full.wav"

    real_replace = os.replace
    fail_once = True

    def fail_full_rename(src: Path, dst: Path) -> None:
        nonlocal fail_once
        if fail_once and Path(dst).name == "cue.full.wav":
            fail_once = False
            raise PermissionError("locked")
        real_replace(src, dst)

    monkeypatch.setattr("gflow_cli.services.sound_generation.os.replace", fail_full_rename)
    gen.complete_bytes = wav_b
    gen.version = 2
    r2 = generate_sounds(plan, generator=gen, force=True)
    assert _statuses(r2) == {"cue": "pending"}
    assert _manifest(plan)["sounds"]["cue"]["status"] == "pending"
    assert full_path.read_bytes() == wav_a

    # Retry finishes renaming the staged complete file and archives c1.
    r3 = generate_sounds(plan, generator=gen)
    assert _statuses(r3) == {"cue": "kept"}
    assert gen.made == ["cue:v1", "cue:v2"]
    assert full_path.read_bytes() == wav_b
    m3 = _manifest(plan)["sounds"]["cue"]
    assert m3["clip_id"] == "c2"
    assert [p["clip_id"] for p in m3["previous_songs"]] == ["c1"]


def test_flow_music_recovery_skips_active_non_remote_song_and_checks_digest(
    tmp_path: Path,
) -> None:
    wav_a = _make_tiny_wav(2.0, freq=220.0)
    wav_b = _make_tiny_wav(2.0, freq=440.0)
    gen = _FakeFlowMusicComplete(wav_b)
    sounds_dir = tmp_path / "sounds"
    sounds_dir.mkdir()
    # 1) Active non-flow-music song exists -> must NOT recover a failed replacement over it.
    (sounds_dir / "cue.mp3").write_bytes(b"active-audio")
    manifest_path = sounds_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "plan": "music.toml",
                "sounds": {
                    "cue": {
                        "id": "cue",
                        "file": "cue.mp3",
                        "status": "failed",
                        "source": "elevenlabs",
                        "prompt": "old",
                        "licence": "terms",
                        "attribution": "",
                        "cost": {"amount": 20, "unit": "credits"},
                        "requested_seconds": 1.0,
                        "delivered_seconds": 1.0,
                        "public_url": None,
                        "failed_attempts": [
                            {
                                "source": "flow-music",
                                "clip_id": "c2",
                                "audio_url": "https://media.flowmusic.app/clips/c2.wav",
                                "full_file": "cue.full.wav",
                                "full_sha256": hashlib.sha256(wav_b).hexdigest(),
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0)
    r1 = generate_sounds(plan, generator=gen)
    assert _statuses(r1) == {"cue": "kept"}
    assert (sounds_dir / "cue.mp3").read_bytes() == b"active-audio"
    assert gen.restored == []

    # 2) No active song, but cue.full.wav holds wrong bytes -> restores instead of reusing.
    (sounds_dir / "cue.mp3").unlink()
    (sounds_dir / "cue.full.wav").write_bytes(wav_a)
    manifest_path.write_text(
        json.dumps(
            {
                "plan": "music.toml",
                "sounds": {
                    "cue": {
                        "id": "cue",
                        "file": "cue.mp3",
                        "status": "failed",
                        "failed_attempts": [
                            {
                                "source": "flow-music",
                                "prompt": "felt piano",
                                "licence": "terms",
                                "attribution": "",
                                "cost": None,
                                "requested_seconds": 1.0,
                                "delivered_seconds": 0.0,
                                "public_url": "https://media.flowmusic.app/clips/c2.wav",
                                "clip_id": "c2",
                                "audio_url": "https://media.flowmusic.app/clips/c2.wav",
                                "full_file": "cue.full.wav",
                                "full_sha256": hashlib.sha256(wav_b).hexdigest(),
                            }
                        ],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    r2 = generate_sounds(plan, generator=gen)
    assert _statuses(r2) == {"cue": "kept"}
    assert gen.restored == ["cue"]
    assert (sounds_dir / "cue.full.wav").read_bytes() == wav_b


def test_flow_music_interrupted_force_settlement_preserves_previous_songs(
    tmp_path: Path,
) -> None:
    wav_a = _make_tiny_wav(2.0, freq=220.0)
    wav_b = _make_tiny_wav(2.0, freq=440.0)
    gen = _FakeFlowMusicComplete(wav_a)
    plan = _write_music_plan(tmp_path, seconds=1.0, start=0.0, fmt="wav")
    generate_sounds(plan, generator=gen)

    # Wrap generate to attach a settle_cost that interrupts after _publish replaced the file.
    gen.complete_bytes = wav_b
    gen.version = 2
    real_generate = gen.generate

    def interrupting_generate(sound: Sound) -> GeneratedSound:
        made = real_generate(sound)

        def boom() -> Cost | None:
            raise KeyboardInterrupt

        return GeneratedSound(
            made.audio_bytes,
            made.provenance,
            settle_cost=boom,
            complete_audio=made.complete_audio,
            complete_ext=made.complete_ext,
        )

    gen.generate = interrupting_generate  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        generate_sounds(plan, generator=gen, force=True)

    # Retry resumes pending cut & preserves c1 in previous_songs without duplicates.
    gen.generate = real_generate  # type: ignore[method-assign]
    r2 = generate_sounds(plan, generator=gen)
    assert _statuses(r2) == {"cue": "kept"}
    assert gen.made == ["cue:v1", "cue:v2"]
    m2 = _manifest(plan)["sounds"]["cue"]
    assert m2["clip_id"] == "c2"
    assert [p["clip_id"] for p in m2["previous_songs"]] == ["c1"]
