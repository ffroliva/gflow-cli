from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from gflow_cli.services.sound_plan import Cost, Provenance, Sound
from gflow_cli.services.word_timings import TimingSource, WordTiming


@dataclass(frozen=True)
class TranscriptionRequest:
    """Audio request; audio_bytes contains 16 kHz mono 16-bit PCM WAV."""

    audio_bytes: bytes
    language: str | None
    model: str


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class Transcript:
    segments: tuple[TranscriptSegment, ...]


class Transcriber(Protocol):
    def transcribe(self, request: TranscriptionRequest) -> Transcript: ...


@dataclass(frozen=True)
class SynthesisRequest:
    text: str
    voice: str | None
    rate: str = "+0%"
    pitch: str = "+0Hz"
    timings: bool = False


@dataclass(frozen=True)
class SynthesisResult:
    audio_bytes: bytes
    media_type: str
    cost: int | None = None
    words: tuple[WordTiming, ...] | None = None
    timing_source: TimingSource | None = None
    language: str | None = None
    timing_error: str | None = None


class SpeechSynthesizer(Protocol):
    def synthesize(self, request: SynthesisRequest) -> SynthesisResult: ...


@dataclass(frozen=True)
class GeneratedSound:
    audio_bytes: bytes
    provenance: Provenance
    # Set when the provider states the charge late: call it once the bytes are saved.
    settle_cost: Callable[[], Cost | None] | None = None
    # Untouched complete song saved beside the trimmed file (flow-music, #2370).
    complete_audio: bytes | None = None
    complete_ext: str | None = None


class GenerationStoppedError(Exception):
    """The caller asked to stop before the paid request, so nothing was charged."""


class SoundGenerator(Protocol):
    """A sound-generation provider; its own limits and prices live behind this port."""

    def check(self, sound: Sound) -> None:
        """Refuse a sound the provider cannot make, before any request is sent."""
        ...

    def expected_cost(self, sound: Sound) -> int:
        """The cost the provider is expected to charge, in its own unit."""
        ...

    def generate(self, sound: Sound) -> GeneratedSound: ...
