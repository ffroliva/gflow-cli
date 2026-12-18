"""Sound-generation provider adapters and source router."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from gflow_cli.errors import ConfigurationError
from gflow_cli.services.sound_generators.elevenlabs import ElevenLabsSoundGenerator
from gflow_cli.services.sound_generators.flow_music import FlowMusicSoundGenerator
from gflow_cli.services.sound_generators.openverse import OpenverseSoundGenerator
from gflow_cli.services.sound_plan import Sound
from gflow_cli.services.speech_ports import GeneratedSound, SoundGenerator


@dataclass(frozen=True)
class SourceRouterSoundGenerator:
    """Dispatch each ``Sound`` to the provider named by ``sound.source``."""

    generators: Mapping[str, SoundGenerator]

    def _for(self, sound: Sound) -> SoundGenerator:
        gen = self.generators.get(sound.source)
        if gen is None:
            raise ConfigurationError(
                f"{sound.id}: source {sound.source!r} is not configured.",
                charged="no",
                remediation_hint="Use one of the supported sources in your sound plan.",
            )
        return gen

    def check(self, sound: Sound) -> None:
        self._for(sound).check(sound)

    def expected_cost(self, sound: Sound) -> int:
        return self._for(sound).expected_cost(sound)

    def generate(self, sound: Sound) -> GeneratedSound:
        return self._for(sound).generate(sound)


__all__ = [
    "ElevenLabsSoundGenerator",
    "FlowMusicSoundGenerator",
    "OpenverseSoundGenerator",
    "SourceRouterSoundGenerator",
]
