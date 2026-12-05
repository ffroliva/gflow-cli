"""Unit tests for the Flow changelog watch (scripts/ci/flow_changelog_watch.py).

Flow announces product changes on flow.google.com/changelogs; the entries ship inside the
public shell bundle (spike 2026-12-05). This job turns each new entry into one issue.
Offline: no network, no `gh`.
"""

from __future__ import annotations

import pytest

from scripts.ci import flow_changelog_watch as cw

# Two entries in the bundle's own shape: the minifier sometimes breaks the line before `id`.
_BUNDLE = (
    'var yzb=[{title:"Side-by-side Tools",date:"12/4/2026",id:"2026-12-03-v0-aaa"},'
    '{title:"Introducing\\u2026 Veo 3.1!",date:"10/29/2025",\nid:"2025-10-28-v0-bbb"}];'
)


def test_entries_are_read_in_both_minified_shapes_with_escapes_decoded() -> None:
    assert cw.entries(_BUNDLE) == [
        cw.Entry("2026-12-03-v0-aaa", "Side-by-side Tools", "12/4/2026"),
        cw.Entry("2025-10-28-v0-bbb", "Introducing… Veo 3.1!", "10/29/2025"),
    ]


def test_a_bundle_without_the_shape_has_no_entries() -> None:
    assert cw.entries('var a=[{name:"x",when:"1/1/2026"}];') == []


def test_the_shell_names_its_bundle() -> None:
    shell = '<script nonce="n" src="/_/mss/app/_/js/k=app.en/m=a&amp;b=1"></script>'
    assert cw.script_url(shell, "https://flow.google.com/") == (
        "https://flow.google.com/_/mss/app/_/js/k=app.en/m=a&b=1"
    )
    assert cw.script_url("<html></html>", "https://flow.google.com/") is None


def test_plan_skips_the_baseline_and_entries_that_already_have_an_issue() -> None:
    found = cw.entries(_BUNDLE) + [cw.Entry("2026-12-10-v0-ccc", "New", "12/10/2026")]
    issues = [{"body": f"text\n{cw.marker('2026-12-03-v0-aaa')}\n"}]  # any state counts
    new = cw.plan(found, issues, baseline={"2025-10-28-v0-bbb"})
    assert [e.id for e in new] == ["2026-12-10-v0-ccc"]


def test_plan_opens_the_oldest_entry_first() -> None:
    found = [cw.Entry("b", "Newer", "12/2/2026"), cw.Entry("a", "Older", "12/1/2026")]
    assert [e.id for e in cw.plan(found, [], baseline=set())] == ["a", "b"]


def test_body_links_the_entry_and_carries_its_marker() -> None:
    entry = cw.Entry("2026-12-03-v0-aaa", "Side-by-side Tools", "12/4/2026")
    text = cw.body(entry)
    assert cw.marker(entry.id) in text
    assert f"{cw.DETAIL_URL}2026-12-03-v0-aaa.html" in text
    assert cw.title(entry) == "Flow changelog: Side-by-side Tools (12/4/2026)"


def test_the_committed_baseline_parses_and_is_not_empty() -> None:
    assert len(cw.load_baseline()) >= 40


def test_a_bundle_with_no_entries_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    # An empty parse is "the bundle changed", never "nothing new": the job must go red.
    monkeypatch.setattr(cw, "_fetch", lambda url: '<script src="/_/js/k=x"></script>')
    monkeypatch.setattr(cw, "_gh", _no_gh)
    assert cw.main(["--dry-run"]) == 2


def test_a_shell_without_a_bundle_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cw, "_fetch", lambda url: "<html></html>")
    monkeypatch.setattr(cw, "_gh", _no_gh)
    assert cw.main(["--dry-run"]) == 2


def test_dry_run_prints_the_plan_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pages = {cw.SHELL: '<script src="/_/js/k=x"></script>'}
    monkeypatch.setattr(cw, "_fetch", lambda url: pages.get(url, _BUNDLE))
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(cw, "_gh", lambda *a, stdin=None: calls.append(a) or "[]")
    monkeypatch.setattr(cw, "load_baseline", lambda: {"2025-10-28-v0-bbb"})
    assert cw.main(["--dry-run"]) == 0
    assert all(call[:2] == ("issue", "list") for call in calls)  # read only
    assert "create Flow changelog: Side-by-side Tools (12/4/2026)" in capsys.readouterr().out


def test_a_real_run_creates_one_labelled_issue_per_new_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {cw.SHELL: '<script src="/_/js/k=x"></script>'}
    monkeypatch.setattr(cw, "_fetch", lambda url: pages.get(url, _BUNDLE))
    calls: list[tuple[tuple[str, ...], str | None]] = []
    monkeypatch.setattr(cw, "_gh", lambda *a, stdin=None: calls.append((a, stdin)) or "[]")
    monkeypatch.setattr(cw, "load_baseline", lambda: {"2025-10-28-v0-bbb"})
    assert cw.main([]) == 0
    creates = [(a, s) for a, s in calls if a[:2] == ("issue", "create")]
    assert len(creates) == 1
    args, stdin = creates[0]
    assert args[args.index("--label") + 1] == cw.LABEL
    assert stdin is not None and cw.marker("2026-12-03-v0-aaa") in stdin


def _no_gh(*_: str, stdin: str | None = None) -> str:
    raise AssertionError("gh must not be called")
