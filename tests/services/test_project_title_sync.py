"""Project title sync from Flow's ``UpteDb`` listing (#1799, wire platform phase 2, Task 7).

The page reader is a fake (the port); the catalog is a real SQLite store, so the #1022
COALESCE rules are exercised as written, not mocked.
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.data.models import ProjectRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    AuthExpiredError,
    AuthMissingError,
    ConfigurationError,
    DataStoreError,
    FlowAccountChooserError,
    FlowApiError,
    NetworkError,
    RateLimitError,
    WireFormatError,
)
from gflow_cli.services import project_title_sync as sync
from gflow_cli.services.project_title_sync import MAX_TITLE_PAGES, sync_project_titles

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[DataRepository]:
    with DataStore.open(tmp_path / "catalog.db") as store:
        r = DataRepository(store)
        for name in ("alice", "bob"):
            r.upsert_profile(name, tmp_path / name)
        yield r


def _project(
    repo: DataRepository, pid: str, title: str, *, profile: str = "alice", source: str = "cli"
) -> None:
    repo.upsert_project(
        ProjectRecord(
            id=str(uuid.uuid4()),
            profile_name=profile,
            flow_project_id=pid,
            title=title,
            source=source,
            created_at="2026-12-01T00:00:00.000Z",
        )
    )


def test_project_titles_reads_one_profiles_catalog_titles(repo: DataRepository) -> None:
    _project(repo, "p1", "One")
    _project(repo, "p2", "Two")
    _project(repo, "p3", "Bob's", profile="bob")

    assert repo.project_titles("alice") == {"p1": "One", "p2": "Two"}
    assert repo.project_titles("nobody") == {}


def _row(pid: str, title: Any) -> list[Any]:
    return [pid, [title, None, [1700000000]]]


class _Pages:
    """A scripted Flow listing: ``pages[token]`` is the frame answered for that token."""

    def __init__(self, pages: dict[str | None, Any]) -> None:
        self.pages = pages
        self.tokens: list[str | None] = []

    async def __call__(self, token: str | None) -> Any:
        self.tokens.append(token)
        answer = self.pages[token]
        if isinstance(answer, Exception):
            raise answer
        return answer


# --- the rename lands; nothing else moves -------------------------------------------------


async def test_a_project_renamed_in_flow_gets_its_new_title(repo: DataRepository) -> None:
    _project(repo, "p1", "Old title", source="gflow-cli")
    read = _Pages({None: [[_row("p1", "New title")]]})

    summary = await sync_project_titles(read, repo, "alice")

    record = repo.get_project("alice", "p1")
    assert record is not None
    assert record.title == "New title"
    assert record.source == "gflow-cli"  # source and created_at keep their own rules
    assert record.created_at == "2026-12-01T00:00:00.000Z"
    assert (summary.titles_written, summary.projects_listed, summary.pages) == (1, 1, 1)
    assert not summary.truncated


async def test_a_later_run_placeholder_does_not_overwrite_the_synced_title(
    repo: DataRepository,
) -> None:
    """#1022: a run's placeholder title never replaces a stored title, synced ones included."""
    _project(repo, "p1", "Old title")
    await sync_project_titles(_Pages({None: [[_row("p1", "Renamed in Flow")]]}), repo, "alice")

    _project(repo, "p1", "gflow-cli video", source="cli")

    record = repo.get_project("alice", "p1")
    assert record is not None
    assert record.title == "Renamed in Flow"


async def test_projects_missing_from_the_catalog_are_not_inserted(repo: DataRepository) -> None:
    _project(repo, "p1", "Same")
    read = _Pages({None: [[_row("p1", "Same"), _row("stranger", "Not ours")]]})

    summary = await sync_project_titles(read, repo, "alice")

    assert repo.get_project("alice", "stranger") is None
    assert repo.get_project(None, "stranger") is None
    assert summary.titles_written == 0  # an unchanged title is not a write
    assert summary.projects_listed == 2


async def test_only_this_profiles_rows_change(repo: DataRepository) -> None:
    _project(repo, "p1", "Bob's title", profile="bob")

    await sync_project_titles(_Pages({None: [[_row("p1", "Flow title")]]}), repo, "alice")

    record = repo.get_project("bob", "p1")
    assert record is not None
    assert record.title == "Bob's title"


async def test_project_filter_limits_the_rows_written(repo: DataRepository) -> None:
    _project(repo, "p1", "a")
    _project(repo, "p2", "b")
    read = _Pages({None: [[_row("p1", "A"), _row("p2", "B")]]})

    summary = await sync_project_titles(read, repo, "alice", project_ids=("p2",))

    assert [repo.get_project("alice", p).title for p in ("p1", "p2")] == ["a", "B"]  # type: ignore[union-attr]
    assert summary.titles_written == 1


async def test_dry_run_counts_but_writes_nothing(repo: DataRepository) -> None:
    _project(repo, "p1", "Old")

    summary = await sync_project_titles(
        _Pages({None: [[_row("p1", "New")]]}), repo, "alice", dry_run=True
    )

    record = repo.get_project("alice", "p1")
    assert record is not None
    assert record.title == "Old"
    assert summary.titles_written == 1


async def test_titles_are_scrubbed_and_blank_or_malformed_rows_are_skipped(
    repo: DataRepository,
) -> None:
    for pid in ("p1", "p2", "p3"):
        _project(repo, pid, "keep")
    rows = [_row("p1", "\x1b[31mRed\x07"), _row("p2", "   "), _row("p3", None), "junk", [5, ["x"]]]

    summary = await sync_project_titles(_Pages({None: [rows]}), repo, "alice")

    titles = [repo.get_project("alice", p).title for p in ("p1", "p2", "p3")]  # type: ignore[union-attr]
    assert titles == ["[31mRed", "keep", "keep"]
    assert summary.titles_written == 1


# --- paging stops -------------------------------------------------------------------------


async def test_paging_follows_the_token_and_stops_at_the_last_page(repo: DataRepository) -> None:
    _project(repo, "p2", "old")
    read = _Pages(
        {
            None: [[_row("p1", "one")], "tok-1", "other"],
            "tok-1": [[_row("p2", "two")]],  # the last page: no token
        }
    )

    summary = await sync_project_titles(read, repo, "alice")

    assert read.tokens == [None, "tok-1"]
    assert (summary.pages, summary.projects_listed, summary.titles_written) == (2, 2, 1)
    assert not summary.truncated


async def test_an_empty_page_after_the_first_is_unparseable(repo: DataRepository) -> None:
    """Flow answers ``[]`` to a token it never issued (#1799 spike); the measured last page
    is ``[rows]`` with no token. So ``[]`` after page 1 is a broken listing, not its end."""
    _project(repo, "p1", "Old")
    read = _Pages({None: [[_row("p1", "one")], "tok-1"], "tok-1": []})

    with pytest.raises(WireReadUnavailable) as exc:
        await sync_project_titles(read, repo, "alice")

    assert exc.value.reason is WireFallbackReason.UNPARSEABLE
    assert repo.get_project("alice", "p1").title == "Old"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "pages",
    [
        {None: [[], "tok-1"]},  # an empty first page that still hands out a token
        {None: [[_row("p1", "one")], "tok-1"], "tok-1": [[], "tok-2"]},
        {None: [[_row("p1", "one")], "tok-1"], "tok-1": [[]]},
    ],
)
async def test_an_empty_row_array_that_does_not_end_page_one_is_unparseable(
    repo: DataRepository, pages: dict[str | None, Any]
) -> None:
    """#1821 review: empty rows with a token would page on to the cap; empty rows after page 1
    are the same broken listing as ``[]`` there."""
    _project(repo, "p1", "Old")
    read = _Pages(pages)

    with pytest.raises(WireReadUnavailable) as exc:
        await sync_project_titles(read, repo, "alice")

    assert exc.value.reason is WireFallbackReason.UNPARSEABLE
    assert len(read.tokens) == len(pages)  # no page read past the empty one
    assert repo.get_project("alice", "p1").title == "Old"  # type: ignore[union-attr]


@pytest.mark.parametrize("frame", [[], [[]], [[], None]])
async def test_an_empty_first_page_is_an_account_with_no_projects(
    repo: DataRepository, frame: Any
) -> None:
    summary = await sync_project_titles(_Pages({None: frame}), repo, "alice")

    assert (summary.projects_listed, summary.pages, summary.titles_written) == (0, 1, 0)
    assert not summary.truncated


@pytest.mark.parametrize("frame", ["rows", {}, {"rows": []}, [None, "tok-2"], ["rows", None]])
@pytest.mark.parametrize("first_page", [True, False])
async def test_a_page_whose_rows_slot_is_not_a_list_is_unparseable(
    repo: DataRepository, frame: Any, first_page: bool
) -> None:
    pages: dict[str | None, Any] = (
        {None: frame} if first_page else {None: [[_row("p1", "one")], "tok-1"], "tok-1": frame}
    )

    with pytest.raises(WireReadUnavailable) as exc:
        await sync_project_titles(_Pages(pages), repo, "alice")
    assert exc.value.reason is WireFallbackReason.UNPARSEABLE


async def test_a_token_cycle_is_caught_when_it_comes_back(repo: DataRepository) -> None:
    read = _Pages(
        {
            None: [[_row("p1", "one")], "A"],
            "A": [[_row("p2", "two")], "B"],
            "B": [[_row("p3", "three")], "A"],  # A -> B -> A
        }
    )

    summary = await sync_project_titles(read, repo, "alice")

    assert read.tokens == [None, "A", "B"]
    assert (summary.pages, summary.projects_listed) == (3, 3)
    assert summary.truncated


async def test_a_project_filter_stops_paging_once_every_wanted_id_is_listed(
    repo: DataRepository,
) -> None:
    _project(repo, "p1", "Old")
    read = _Pages(
        {
            None: [[_row("p1", "New")], "tok-1"],
            "tok-1": [[_row("p2", "two")], "tok-2"],
            "tok-2": [[_row("p3", "three")]],
        }
    )

    summary = await sync_project_titles(read, repo, "alice", project_ids=["p1"])

    assert read.tokens == [None]
    assert (summary.pages, summary.titles_written, summary.truncated) == (1, 1, False)
    assert repo.get_project("alice", "p1").title == "New"  # type: ignore[union-attr]


async def test_a_project_listed_with_a_blank_title_still_stops_paging(
    repo: DataRepository,
) -> None:
    _project(repo, "p1", "Old")
    _project(repo, "p2", "Kept")
    read = _Pages(
        {
            None: [[_row("p1", "New"), _row("p2", "  ")], "tok-1"],
            "tok-1": WireReadUnavailable(WireFallbackReason.RPC_ERROR),
        }
    )

    summary = await sync_project_titles(read, repo, "alice", project_ids=["p1", "p2"])

    assert read.tokens == [None]
    assert (summary.projects_listed, summary.titles_written) == (2, 1)  # p2 was listed too
    assert repo.get_project("alice", "p2").title == "Kept"  # type: ignore[union-attr]


@pytest.mark.parametrize("token", [7, ["tok"], {"t": 1}])
async def test_a_page_token_that_is_not_a_string_writes_nothing(
    repo: DataRepository, token: object
) -> None:
    _project(repo, "p1", "Old")
    read = _Pages({None: [[_row("p1", "New")], token]})

    with pytest.raises(WireReadUnavailable) as exc:
        await sync_project_titles(read, repo, "alice")
    assert exc.value.reason is WireFallbackReason.UNPARSEABLE
    assert repo.get_project("alice", "p1").title == "Old"  # type: ignore[union-attr]


async def test_a_lock_error_on_a_later_row_writes_no_title(
    repo: DataRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    for pid in ("p1", "p2", "p3"):
        _project(repo, pid, "Old")
    store = repo.store
    real = store.conn

    class _LocksOnSecondUpdate:
        updates = 0

        def execute(self, sql: str, *args: Any) -> Any:
            if "UPDATE projects" in sql:
                self.updates += 1
                if self.updates == 2:
                    raise sqlite3.OperationalError("database is locked")
            return real.execute(sql, *args)

    monkeypatch.setattr(store, "conn", _LocksOnSecondUpdate())
    rows = [_row(pid, "New") for pid in ("p1", "p2", "p3")]

    with pytest.raises(DataStoreError):
        await sync_project_titles(_Pages({None: [rows]}), repo, "alice")

    monkeypatch.setattr(store, "conn", real)
    assert [repo.get_project("alice", p).title for p in ("p1", "p2", "p3")] == ["Old"] * 3  # type: ignore[union-attr]


async def test_a_repeated_token_stops_paging(repo: DataRepository) -> None:
    read = _Pages(
        {
            None: [[_row("p1", "one")], "tok-1"],
            "tok-1": [[_row("p2", "two")], "tok-1"],  # Flow hands back the same token
        }
    )

    summary = await sync_project_titles(read, repo, "alice")

    assert read.tokens == [None, "tok-1"]
    assert summary.truncated  # the listing did not end on its own


async def test_paging_stops_at_the_page_cap_and_says_so(repo: DataRepository) -> None:
    class _Endless:
        calls = 0

        async def __call__(self, token: str | None) -> Any:
            self.calls += 1
            return [[_row(f"p{self.calls}", "t")], f"tok-{self.calls}"]

    read = _Endless()

    summary = await sync_project_titles(read, repo, "alice")

    assert read.calls == MAX_TITLE_PAGES
    assert summary.pages == MAX_TITLE_PAGES
    assert summary.truncated


# --- the direct read is unavailable: say so, change nothing ------------------------------


async def test_a_failure_on_a_later_page_writes_nothing(repo: DataRepository) -> None:
    _project(repo, "p1", "Old")
    read = _Pages(
        {
            None: [[_row("p1", "New")], "tok-1"],
            "tok-1": WireReadUnavailable(WireFallbackReason.NETWORK),
        }
    )

    with pytest.raises(WireReadUnavailable):
        await sync_project_titles(read, repo, "alice")

    record = repo.get_project("alice", "p1")
    assert record is not None
    assert record.title == "Old"


_ERROR_FOR_REASON: dict[WireFallbackReason, type[Exception]] = {
    WireFallbackReason.SIGNED_OUT_SHELL: AuthExpiredError,
    WireFallbackReason.HTTP_401: AuthExpiredError,
    WireFallbackReason.REDIRECT: AuthExpiredError,
    WireFallbackReason.STORE_UNREADABLE: AuthMissingError,
    WireFallbackReason.NO_CHROME_VERSION: AuthMissingError,
    WireFallbackReason.NETWORK: NetworkError,
    WireFallbackReason.REPLY_LOST: NetworkError,
    WireFallbackReason.HTTP_400: FlowApiError,
    WireFallbackReason.HTTP_ERROR: FlowApiError,
    WireFallbackReason.RPC_ERROR: FlowApiError,
    WireFallbackReason.UNPARSEABLE: WireFormatError,
    WireFallbackReason.UNEXPECTED: WireFormatError,
    WireFallbackReason.PROXY_CONFIGURED: ConfigurationError,
    WireFallbackReason.DISABLED: ConfigurationError,
    WireFallbackReason.ACCOUNT_MISMATCH: FlowAccountChooserError,
}


def test_every_unavailable_reason_has_a_decided_error_class() -> None:
    assert set(_ERROR_FOR_REASON) == set(WireFallbackReason)


@pytest.mark.parametrize(("reason", "error"), list(_ERROR_FOR_REASON.items()))
async def test_an_unavailable_direct_read_maps_to_a_typed_error_that_charged_nothing(
    repo: DataRepository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: WireFallbackReason,
    error: type[Exception],
) -> None:
    _project(repo, "p1", "Old")

    async def _refuse(*_a: object, **_k: object) -> object:
        raise WireReadUnavailable(reason)

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _refuse)

    with pytest.raises(error) as exc:
        await sync.sync_titles_from_flow(tmp_path, repo, "alice", wire_reads=True)

    assert type(exc.value) is error
    assert exc.value.charged == "no"  # type: ignore[attr-defined]
    assert exc.value.route == sync.ROUTE  # type: ignore[attr-defined]
    assert reason.value in str(exc.value)
    assert repo.get_project("alice", "p1").title == "Old"  # type: ignore[union-attr]


async def test_wire_reads_switched_off_refuses_without_a_read(
    repo: DataRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _never(*_a: object, **_k: object) -> object:
        raise AssertionError("no read may be sent while GFLOW_CLI_WIRE_READS is off")

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _never)

    with pytest.raises(ConfigurationError) as exc:
        await sync.sync_titles_from_flow(tmp_path, repo, "alice", wire_reads=False)
    assert "GFLOW_CLI_WIRE_READS" in (exc.value.remediation_hint or "")


async def test_a_throttle_window_names_the_title_sync_and_charged_nothing(
    repo: DataRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = RateLimitError(
        "HTTP 429",
        status=429,
        route="credits_wire",
        retry_after=30.0,
        remediation_hint="wait a minute, then read the balance again.",
    )

    async def _throttled(*_a: object, **_k: object) -> object:
        raise original

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _throttled)

    with pytest.raises(RateLimitError) as exc:
        await sync.sync_titles_from_flow(tmp_path, repo, "alice", wire_reads=True)

    assert (exc.value.route, exc.value.charged, exc.value.status) == (sync.ROUTE, "no", 429)
    assert exc.value.retry_after == 30.0
    assert "balance" not in (exc.value.remediation_hint or "")
    assert exc.value.__cause__ is original


async def test_a_network_failure_from_the_throttle_gate_charged_nothing(
    repo: DataRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = NetworkError("HTTP 503", status=503, route="credits_wire")

    async def _unavailable(*_a: object, **_k: object) -> object:
        raise original

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _unavailable)

    with pytest.raises(NetworkError) as exc:
        await sync.sync_titles_from_flow(tmp_path, repo, "alice", wire_reads=True)

    assert (exc.value.route, exc.value.charged, exc.value.status) == (sync.ROUTE, "no", 503)
    assert exc.value.__cause__ is original


async def test_the_flow_reader_passes_each_token_to_the_wire(
    repo: DataRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project(repo, "p1", "Old")
    seen: list[tuple[Path, str | None]] = []

    async def _page(profile_dir: Path, token: str | None, **_k: object) -> object:
        seen.append((profile_dir, token))
        return [[_row("p1", "New")], "t2"] if token is None else [[_row("p2", "Two")]]

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _page)

    summary = await sync.sync_titles_from_flow(tmp_path, repo, "alice", wire_reads=True)

    assert seen == [(tmp_path, None), (tmp_path, "t2")]
    assert summary.titles_written == 1


# --- #1815: one project's contents (Zzl0ze) over the same rules -------------------------


async def test_the_contents_reader_returns_the_wire_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[Path, str]] = []

    async def _contents(profile_dir: Path, project_id: str, **_k: object) -> object:
        seen.append((profile_dir, project_id))
        return [None, [], []]

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _contents)

    assert await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=True) == [
        None,
        [],
        [],
    ]
    assert seen == [(tmp_path, "p1")]


@pytest.mark.parametrize(("reason", "error"), list(_ERROR_FOR_REASON.items()))
async def test_an_unavailable_contents_read_maps_to_a_typed_error_that_charged_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: WireFallbackReason,
    error: type[Exception],
) -> None:
    async def _refuse(*_a: object, **_k: object) -> object:
        raise WireReadUnavailable(reason)

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _refuse)

    with pytest.raises(error) as exc:
        await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=True)

    assert type(exc.value) is error
    assert exc.value.charged == "no"  # type: ignore[attr-defined]
    assert exc.value.route == sync.CONTENTS_ROUTE  # type: ignore[attr-defined]


async def test_a_throttled_contents_read_names_its_route_and_charged_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _throttled(*_a: object, **_k: object) -> object:
        raise RateLimitError("RPC status 8", route="credits_wire", retry_after=60.0)

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _throttled)

    with pytest.raises(RateLimitError) as exc:
        await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=True)
    assert (exc.value.route, exc.value.charged) == (sync.CONTENTS_ROUTE, "no")


async def test_a_contents_read_with_wire_reads_off_refuses_without_a_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _never(*_a: object, **_k: object) -> object:
        raise AssertionError("no read may be sent while GFLOW_CLI_WIRE_READS is off")

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _never)

    with pytest.raises(ConfigurationError) as exc:
        await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=False)
    assert exc.value.route == sync.CONTENTS_ROUTE


async def test_a_project_flow_answers_not_found_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project deleted in Flow answers RPC status 5 (measured 2026-12-08)."""
    from gflow_cli.services.catalog_sync import ProjectGone

    async def _gone(*_a: object, **_k: object) -> object:
        raise WireReadUnavailable(WireFallbackReason.RPC_ERROR, codes=(5,))

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _gone)

    with pytest.raises(ProjectGone):
        await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=True)


async def test_an_unavailable_contents_read_names_that_read_and_keeps_earlier_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _signed_out(*_a: object, **_k: object) -> object:
        raise WireReadUnavailable(WireFallbackReason.HTTP_401)

    monkeypatch.setattr(sync.flow_wire, "read_project_contents", _signed_out)

    with pytest.raises(AuthExpiredError) as exc:
        await sync.read_project_contents_from_flow(tmp_path, "p1", wire_reads=True)
    assert "project contents" in exc.value.detail
    assert "nothing changed" not in exc.value.detail
