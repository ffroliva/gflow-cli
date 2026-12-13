"""Finding a run's clip in the project after its submit reply was lost (#1141, #2041)."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import structlog

from gflow_cli.api.transports._mc_common import (
    LISTING_RPC,
    MIGRATED_PROJECT_URL,
    PROMPT_MATCH_MARGIN_S,
    _outcome_unknown,
)
from gflow_cli.api.transports.batchexecute import (
    GenerationRecord,
    generation_records_matching,
)
from gflow_cli.errors import TransportTimeoutError

log = structlog.get_logger(__name__)


@dataclass
class _ClipByPrompt:
    """Finds a t2v clip, or a clip-editor edit, after a lost submit reply, or refuses (#1141,
    #2041).

    Polls only collect candidates, because a per-reply decision cannot see a second
    same-prompt run. The listing, the one global view, decides."""

    project_id: str
    prompt: str
    model_key: str
    clicked_at: float
    #: An edit is matched by the version it edited, not by a model key.
    source_workflow_id: str | None = None
    candidates: dict[str, GenerationRecord] = field(default_factory=lambda: {})

    def _in_window(self, created: int | None) -> bool:
        if created is None:
            return False
        return (
            self.clicked_at - PROMPT_MATCH_MARGIN_S
            <= created
            <= time.time() + PROMPT_MATCH_MARGIN_S
        )

    def _is_older(self, created: int | None) -> bool:
        return created is not None and created < self.clicked_at - PROMPT_MATCH_MARGIN_S

    def _matches(self, rid: str, payload: Any) -> list[tuple[GenerationRecord, int | None]]:
        return generation_records_matching(
            rid,
            payload,
            project_id=self.project_id,
            prompt=self.prompt,
            model_key=self.model_key,
            source_workflow_id=self.source_workflow_id,
        )

    def _refusal(self, reason: str) -> TransportTimeoutError:
        log.warning("migrated.video_recovery_refused", reason=reason)
        return _outcome_unknown(
            f"migrated host: the submit reply body was lost and {reason}, so this run cannot "
            f"tell its clip from another one; it may still finish in "
            f"{MIGRATED_PROJECT_URL.format(project_id=self.project_id)}"
        )

    def note_poll(self, rid: str, payload: Any) -> TransportTimeoutError | None:
        """Collect running matches. A finished one is another run's, not a candidate."""
        for rec, created in self._matches(rid, payload):
            if rec.workflow_id in self.candidates:
                # A clip can finish during the listing read, and no poll names it again.
                self.candidates[rec.workflow_id] = rec
                continue
            if not rec.is_running:
                continue
            if not self._in_window(created):
                return self._refusal(f"running clip {rec.media_id} is older than this run")
            self.candidates[rec.workflow_id] = rec
        return None

    def decide(self, listing: Any | None) -> GenerationRecord:
        """The one clip, or the refusal. A listing that did not answer proves nothing."""
        if listing is None:
            raise self._refusal("the project listing did not answer")
        listed: set[str] = set()
        for rec, created in self._matches(LISTING_RPC, listing):
            if self._in_window(created):
                listed.add(rec.workflow_id)
                seen = self.candidates.get(rec.workflow_id)
                if seen is None or seen.is_running:
                    self.candidates[rec.workflow_id] = rec
            elif rec.is_running or not self._is_older(created):
                # Newer than the clock allows means the clock is behind, so the window
                # cannot be trusted to have excluded an older finished clip.
                raise self._refusal(f"clip {rec.media_id} falls outside this run's window")
        if len(self.candidates) != 1:
            # Edits of one clip share its media id; only the version tells them apart.
            ids = ", ".join(
                sorted(
                    r.media_id if self.source_workflow_id is None else r.workflow_id
                    for r in self.candidates.values()
                )
            )
            raise self._refusal(f"{len(self.candidates)} clips match its prompt ({ids})")
        ((workflow_id, rec),) = self.candidates.items()
        if workflow_id not in listed:
            raise self._refusal(f"the project listing does not name clip {rec.media_id}")
        return rec
