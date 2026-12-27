"""Click-runner tests for `gflow models` (no network — pure catalog)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli_models import build_catalog


def test_models_json_lists_image_and_video() -> None:
    runner = CliRunner()
    from gflow_cli.cli import main

    result = runner.invoke(main, ["models", "--json"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert set(data) == {"image", "video", "provenance"}
    assert data["provenance"] == {"source": "static", "observed_at": None}

    by_img = {m["name"]: m for m in data["image"]["models"]}
    assert {"NARWHAL", "HARBOR_SEAL"} <= set(by_img)
    # Caps must agree with the i2i ref-cap feature.
    assert by_img["HARBOR_SEAL"]["ref_cap"] == 3
    assert by_img["NARWHAL"]["ref_cap"] == 10
    assert by_img["BELUGA_THINKING_MED"]["ref_cap"] == 14
    assert by_img["NARWHAL"]["default"] is True

    by_vid = {m["name"]: m for m in data["video"]["models"]}
    assert by_vid["omni_1_2_flash"]["ref_cap"] == 7
    assert by_vid["omni_1_2_flash"]["max_duration"] == 15
    assert set(by_vid["omni_1_2_flash"]["aliases"]) == {"omni-1.2-flash", "omni-1.2"}
    assert by_vid["veo_3_1_lite"]["ref_cap"] == 3
    # Veo 3.1 duration controls expose 4s, 6s, and 8s in the current matrix.
    assert by_vid["veo_3_1_lite"]["max_duration"] == 8


@pytest.mark.usefixtures("no_retired_models")
def test_catalog_video_entries_carry_retires_on() -> None:
    """#1375: each video model says when Flow retires it (ISO date) or null; existing keys stay."""
    by_name = {m["name"]: m for m in build_catalog()["video"]["models"]}
    assert by_name["veo_3_1_fast"]["retires_on"] == "2026-12-07"
    assert by_name["veo_3_1_quality"]["retires_on"] == "2026-12-07"
    assert by_name["omni_flash"]["retires_on"] == "2026-12-07"
    assert by_name["veo_3_1_lite"]["retires_on"] is None
    assert by_name["omni_1_2_flash"]["retires_on"] is None
    for entry in by_name.values():
        assert {"name", "aliases", "ref_cap", "max_duration", "durations", "retires_on"} <= set(
            entry
        )


def test_catalog_image_entries_carry_retires_on() -> None:
    """#2048: image entries carry the same three retirement keys as video ones."""
    by_name = {m["name"]: m for m in build_catalog()["image"]["models"]}
    assert by_name["GEM_PIX_2"]["retires_on"] == "2026-12-22"
    assert by_name["NARWHAL"]["retires_on"] is None
    for entry in by_name.values():
        assert entry["retires_on_source"] == "static"
        assert entry["retires_on_observed_at"] is None


def test_the_image_table_and_show_say_retires_on() -> None:
    assert "2026-12-22" in _invoke("list").output
    assert "2026-12-22" in _invoke("show", "nano-pro").output


def test_models_table_renders_without_json() -> None:
    runner = CliRunner()
    from gflow_cli.cli import main

    result = runner.invoke(main, ["models"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    assert "NARWHAL" in result.output
    assert "omni_1_2_flash" in result.output


def test_catalog_aliases_are_all_gen_command_accepted() -> None:
    """Every alias the catalog advertises MUST be accepted by the gen command's
    `--model` Choice — else a UI picks an alias the gen command rejects with a
    Click usage error (exit 2). Regression guard for that exact mismatch."""
    from gflow_cli.cli_models import _VIDEO_CLI_MODELS
    from gflow_cli.image_batch import ALLOWED_MODELS

    catalog = build_catalog()
    for m in catalog["image"]["models"]:
        assert m["aliases"], f"{m['name']} has no CLI alias"
        for a in m["aliases"]:
            assert a in ALLOWED_MODELS, f"image alias {a!r} not in --model Choice"
    for m in catalog["video"]["models"]:
        assert m["aliases"], f"{m['name']} has no CLI alias"
        for a in m["aliases"]:
            assert a in _VIDEO_CLI_MODELS, f"video alias {a!r} not in --model Choice"

    # The previously-broken defaults now resolve to accepted aliases.
    by_img = {m["name"]: m for m in catalog["image"]["models"]}
    assert by_img["NARWHAL"]["aliases"] == ["nano2", "nano21", "nano2.1", "nano-2.1"]
    by_vid = {m["name"]: m for m in catalog["video"]["models"]}
    assert by_vid["omni_1_2_flash"]["aliases"] == ["omni-1.2-flash", "omni-1.2"]


def test_catalog_video_aspects_are_all_gen_command_accepted() -> None:
    """Same regression guard as the alias check, applied to video aspects.

    ``video_api.aspect_choices()`` returns 9:16, 16:9, AND 1:1 (the underlying
    ``Aspect`` enum has SQUARE), but ``cli_video.py``'s ``--aspect`` Choice
    only accepts ``9:16`` / ``16:9``. Advertising ``1:1`` in the catalog
    would mislead a UI into passing a value the gen command rejects with a
    Click usage error (exit 2).
    """
    from gflow_cli.cli_models import _VIDEO_CLI_ASPECTS

    catalog = build_catalog()
    video_ratios = {a["ratio"] for a in catalog["video"]["aspects"]}
    assert video_ratios == set(_VIDEO_CLI_ASPECTS), (
        f"catalog video aspects {sorted(video_ratios)} must match "
        f"--aspect Choice {sorted(_VIDEO_CLI_ASPECTS)} exactly; "
        "any drift leaks an unaccepted value to UI consumers."
    )
    assert "1:1" not in video_ratios, (
        "video catalog must NOT advertise 1:1 — `gflow video t2v --aspect 1:1` "
        "exits with Click invalid-choice (only 9:16 / 16:9 are accepted)."
    )


def test_catalog_image_aspects_match_cli_choices_with_all_14_ratios() -> None:
    from gflow_cli.image_batch import ALLOWED_ASPECT_RATIOS
    from gflow_cli.mcp.tools import gflow_list_models

    catalog = build_catalog()
    ratios = [a["ratio"] for a in catalog["image"]["aspects"]]
    assert ratios == list(ALLOWED_ASPECT_RATIOS)
    assert len(ratios) == 14
    assert {"4:5", "5:4", "21:9", "3:2", "2:3", "8:1", "1:8", "4:1", "1:4"} <= set(ratios)
    mcp_ratios = [a["ratio"] for a in asyncio.run(gflow_list_models())["image"]["aspects"]]
    assert mcp_ratios == ratios


def test_image_models_carry_flow_product_label() -> None:
    """#1038: the catalog names each image model the way Flow's menu does."""
    by_img = {m["name"]: m for m in build_catalog()["image"]["models"]}

    assert by_img["NARWHAL"]["label"] == "Nano Banana 2.1 (labs last showed Nano Banana 2)"
    assert by_img["GEM_PIX_2"]["label"] == "Nano Banana Pro"
    assert by_img["HARBOR_SEAL"]["label"] == "Nano Banana 2 Lite"
    assert by_img["BELUGA_THINKING_MED"]["label"] == "Nano Banana 3"
    assert "IMAGEN_3_5" not in by_img


def test_models_table_shows_label() -> None:
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, ["models"], catch_exceptions=False)

    assert "Nano Banana Pro" in result.output


def test_nano_2_1_spellings_select_the_nano2_tier() -> None:
    """#1038: Flow's menu says 2.1, so `--model nano2.1` and manifests must accept it."""
    from gflow_cli.api.image import Model
    from gflow_cli.image_batch import ALLOWED_MODELS

    for alias in ("nano21", "nano2.1", "nano-2.1"):
        assert alias in ALLOWED_MODELS
        assert Model.from_cli(alias) is Model.NARWHAL


def test_nano3_spellings_select_nano_banana_3_tier() -> None:
    from gflow_cli.api.image import Model
    from gflow_cli.image_batch import ALLOWED_MODELS

    for alias in ("nano3", "nano-3"):
        assert alias in ALLOWED_MODELS
        assert Model.from_cli(alias) is Model.BELUGA_THINKING_MED


# --- #1196: `models list` / `models show <id>` --------------------------------


def _invoke(*args: str) -> Any:
    from gflow_cli.cli import main

    return CliRunner().invoke(main, ["models", *args], catch_exceptions=False)


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_bare_models_is_an_alias_of_models_list(extra: list[str]) -> None:
    bare = _invoke(*extra)
    listed = _invoke("list", *extra)

    assert bare.exit_code == listed.exit_code == 0, bare.output + listed.output
    assert bare.output == listed.output


def _entries(catalog: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for kind in ("image", "video") for m in catalog[kind]["models"]]


def _mcp_entries() -> list[dict[str, Any]]:
    from gflow_cli.mcp.tools import gflow_list_models

    return _entries(asyncio.run(gflow_list_models()))


# Ids come from the pure catalog: the MCP tool records telemetry, so it runs only inside a
# test, after the autouse fixtures have isolated the home and switched telemetry off.
@pytest.mark.parametrize(
    ("model_id", "name"),
    [(i, e["name"]) for e in _entries(build_catalog()) for i in (e["name"], *e["aliases"])],
    ids=lambda v: str(v),
)
def test_models_show_json_is_the_mcp_entry_for_that_model(model_id: str, name: str) -> None:
    """One serializer: `show --json` emits exactly what gflow_list_models carries."""
    [entry] = [e for e in _mcp_entries() if e["name"] == name]
    result = _invoke("show", model_id, "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == entry, model_id


def test_models_show_matches_case_insensitively() -> None:
    result = _invoke("show", "narwhal", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["name"] == "NARWHAL"


def test_group_json_flag_reaches_show() -> None:
    result = _invoke("--json", "show", "omni-1.2-flash")

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["name"] == "omni_1_2_flash"


def test_models_list_id() -> None:
    result = _invoke("list", "-o", "id")
    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    assert "omni_1_2_flash" in lines
    assert "NARWHAL" in lines


def test_models_show_id() -> None:
    result = _invoke("show", "omni-1.2-flash", "-o", "id")
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "omni_1_2_flash"


def test_models_show_table_names_the_model() -> None:
    result = _invoke("show", "omni-1.2-flash")

    assert result.exit_code == 0, result.output
    assert "omni_1_2_flash" in result.output
    assert "16:9" in result.output


@pytest.mark.parametrize(
    ("typo", "expected"), [("narwal", "NARWHAL"), ("omni-1.2-flsh", "omni-1.2-flash")]
)
def test_unknown_model_exits_2_with_closest_matches(typo: str, expected: str) -> None:
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, ["models", "show", typo])

    assert result.exit_code == 2, result.output
    assert expected in result.output


def test_model_ids_are_unique_across_kinds_ignoring_case() -> None:
    """`show` looks ids up case-insensitively across image AND video."""
    ids = [i.lower() for e in _mcp_entries() for i in {e["name"], *e["aliases"]}]
    assert len(ids) == len(set(ids))


# --- #1196 review: durations, lookup spellings, suggestions, table labels -----


def test_video_entries_carry_their_selectable_durations() -> None:
    from gflow_cli.api import video as video_api

    for entry in _mcp_entries():
        if "max_duration" not in entry:
            continue
        model = video_api.VideoModel(entry["name"])
        assert entry["durations"] == list(video_api.duration_choices_for(model))
        assert max(entry["durations"]) == entry["max_duration"]

    shown = json.loads(_invoke("show", "veo-lite", "--json").output)
    assert shown["durations"] == [4, 6, 8]


@pytest.mark.parametrize(
    ("spelling", "name"),
    [
        ("Omni-1.2-Flash", "omni_1_2_flash"),
        ("veo_lite", "veo_3_1_lite"),
        (" omni-1.2-flash", "omni_1_2_flash"),
        ("Omni 1.2 Flash", "omni_1_2_flash"),
        ("NARWHAL", "NARWHAL"),
    ],
)
def test_show_accepts_every_spelling_the_generate_commands_accept(spelling: str, name: str) -> None:
    result = _invoke("show", spelling, "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["name"] == name


def _unknown(model_id: str) -> str:
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, ["models", "show", model_id])
    assert result.exit_code == 2, result.output
    return result.output


def test_unknown_prefix_still_gets_a_substring_suggestion() -> None:
    assert "veo" in _unknown("veo").split("Did you mean:")[1]


def test_suggestions_name_each_model_at_most_once() -> None:
    from gflow_cli.cli_models import find_model

    catalog = build_catalog()
    hint = _unknown("nano").split("Did you mean:")[1].split("?")[0]
    names = [find_model(catalog, s.strip())[1]["name"] for s in hint.split(",")]
    assert len(names) == len(set(names)), hint


def test_show_table_uses_list_labels_and_no_tiers() -> None:
    video = _invoke("show", "omni-1.2-flash").output
    image = _invoke("show", "nano2").output

    assert "max dur (s)" in video
    assert "ref cap" in video
    assert "3, 4, 5, 6" in video
    assert "tiers" not in video
    assert "Flow name" in image
    assert "True" not in image


@pytest.mark.usefixtures("no_retired_models")
def test_list_table_shows_when_flow_retires_each_video_model() -> None:
    """#1375 scenario 6: the table names the retirement date; a model staying shows none."""
    out = _invoke("list").output
    video = out[out.index("video models") :]

    assert "retires on" in video
    fast = next(line for line in video.splitlines() if "veo_3_1_fast" in line)
    lite = next(line for line in video.splitlines() if "veo_3_1_lite" in line)
    assert "2026-12-07" in fast
    assert "2026-12-07" not in lite


@pytest.mark.usefixtures("no_retired_models")
def test_show_table_says_retires_on_without_python_none() -> None:
    assert "2026-12-07" in _invoke("show", "veo-fast").output
    lite = _invoke("show", "veo-lite").output
    assert "retires on" in lite
    assert "None" not in lite


# --- #1375 slice 2: live catalog read, --profile, --refresh, provenance ------


@pytest.mark.usefixtures("no_retired_models")
def test_models_list_and_show_prefer_live_catalog_and_record_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, date, datetime
    from pathlib import Path

    from gflow_cli.api import flow_wire
    from gflow_cli.config import get_settings
    from gflow_cli.services import model_catalog as svc

    fixture = Path(__file__).parent.parent / "fixtures" / "flow_htrjv_model_families.json"
    families = json.loads(fixture.read_text(encoding="utf-8"))["families"]
    moved = []
    for raw in families:
        entry = list(raw)
        if entry[3] == "veo_3_1_fast":
            entry[6] = [2026, 12, 19]
        elif entry[3] == "veo_3_1_quality":
            entry[6] = None
        elif entry[3] == "nano_banana_pro":
            entry += [None] * (7 - len(entry))
            entry[6] = [2026, 12, 30]
        moved.append(entry)

    pdir = get_settings().profile_subdir("denon")
    pdir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    from gflow_cli.config import reset_settings

    reset_settings()

    seen: list[Path] = []

    async def fake_read(profile_dir: Path, *, settings: Any = None) -> object:
        del settings
        seen.append(profile_dir)
        return [moved]

    monkeypatch.setattr(flow_wire, "read_model_catalog", fake_read)
    observed = datetime(2026, 12, 3, 21, 30, 0, tzinfo=UTC)
    monkeypatch.setattr(svc, "_utc_now", lambda: observed)

    listed = _invoke("list", "-o", "json", "--profile", "denon")
    assert listed.exit_code == 0, listed.output
    data = json.loads(listed.output)
    assert data["provenance"] == {"source": "live", "observed_at": "2026-12-03T21:30:00Z"}
    by_vid = {m["name"]: m for m in data["video"]["models"]}
    assert by_vid["veo_3_1_fast"]["retires_on"] == "2026-12-19"
    assert by_vid["veo_3_1_fast"]["retires_on_source"] == "live"
    assert by_vid["veo_3_1_fast"]["retires_on_observed_at"] == "2026-12-03T21:30:00Z"
    assert by_vid["veo_3_1_quality"]["retires_on"] is None
    assert by_vid["omni_flash"]["retires_on"] == "2026-12-07"
    pro = {m["name"]: m for m in data["image"]["models"]}["GEM_PIX_2"]
    assert (pro["retires_on"], pro["retires_on_source"]) == ("2026-12-30", "live")
    assert seen == [pdir]

    # `show --json` matches `list --json` and reuses the fresh snapshot (no second wire call).
    shown = _invoke("show", "veo-fast", "-o", "json", "--profile", "denon")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output) == by_vid["veo_3_1_fast"]
    assert seen == [pdir]

    # `--refresh` bypasses the snapshot and hits the wire again.
    refreshed = _invoke("--profile", "denon", "--refresh", "list", "-o", "json")
    assert refreshed.exit_code == 0, refreshed.output
    assert seen == [pdir, pdir]
    refreshed_data = json.loads(refreshed.output)
    assert refreshed_data["provenance"] == {"source": "live", "observed_at": "2026-12-03T21:30:00Z"}
    refreshed_vid = {m["name"]: m for m in refreshed_data["video"]["models"]}
    assert date.fromisoformat(refreshed_vid["veo_3_1_fast"]["retires_on"]) == date(2026, 12, 19)


def test_models_caches_incomplete_reply_and_refresh_rereads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2260: `gflow models` caches readable dates from an incomplete reply for 24 h
    without re-reading on each run, while `--refresh` still reads the catalog again."""
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from gflow_cli.api import flow_wire
    from gflow_cli.config import get_settings, reset_settings
    from gflow_cli.services import model_catalog as svc

    fixture = Path(__file__).parent.parent / "fixtures" / "flow_htrjv_model_families.json"
    families = json.loads(fixture.read_text(encoding="utf-8"))["families"]
    first_reply = []
    second_reply = []
    for raw in families:
        if raw[3] == "veo_3_1_lite_low_priority":
            continue
        entry1 = list(raw)
        entry2 = list(raw)
        if entry1[3] == "veo_3_1_lite":
            entry1 += [None] * (7 - len(entry1))
            entry1[6] = [2027, 2, 1]
            entry2 += [None] * (7 - len(entry2))
            entry2[6] = [2027, 3, 1]
        first_reply.append(entry1)
        second_reply.append(entry2)

    pdir = get_settings().profile_subdir("denon")
    pdir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()

    payloads = [first_reply, second_reply]
    seen: list[Path] = []

    async def fake_read(profile_dir: Path, *, settings: Any = None) -> object:
        del settings
        seen.append(profile_dir)
        return [payloads[min(len(seen) - 1, len(payloads) - 1)]]

    t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    now = [t0]
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake_read)
    monkeypatch.setattr(svc, "_utc_now", lambda: now[0])

    first = _invoke("list", "-o", "json", "--profile", "denon")
    assert first.exit_code == 0, first.output
    data1 = json.loads(first.output)
    assert data1["provenance"] == {"source": "live", "observed_at": "2026-12-24T12:00:00Z"}
    vid1 = {m["name"]: m for m in data1["video"]["models"]}
    assert vid1["veo_3_1_lite"]["retires_on"] == "2027-02-01"
    assert vid1["veo_3_1_lite_lower_priority"]["retires_on"] is None
    assert vid1["veo_3_1_lite_lower_priority"]["retires_on_source"] == "static"
    assert seen == [pdir]

    # Within 24 h, a second run reuses the saved incomplete snapshot without touching the wire.
    now[0] = t0 + timedelta(hours=2)
    second = _invoke("list", "-o", "json", "--profile", "denon")
    assert second.exit_code == 0, second.output
    assert json.loads(second.output) == data1
    assert seen == [pdir]

    # `--refresh` still reads Flow and updates the incomplete snapshot.
    now[0] = t0 + timedelta(hours=3)
    refreshed = _invoke("--profile", "denon", "--refresh", "list", "-o", "json")
    assert refreshed.exit_code == 0, refreshed.output
    data3 = json.loads(refreshed.output)
    assert seen == [pdir, pdir]
    assert data3["provenance"] == {"source": "live", "observed_at": "2026-12-24T15:00:00Z"}
    vid3 = {m["name"]: m for m in data3["video"]["models"]}
    assert vid3["veo_3_1_lite"]["retires_on"] == "2027-03-01"


def test_show_validates_the_id_before_any_catalog_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from gflow_cli.api import flow_wire
    from gflow_cli.config import get_settings, reset_settings

    get_settings().profile_subdir("denon").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()
    seen: list[Path] = []

    async def fake_read(profile_dir: Path, *, settings: Any = None) -> object:
        del settings
        seen.append(profile_dir)
        return []

    monkeypatch.setattr(flow_wire, "read_model_catalog", fake_read)

    result = _invoke("show", "nosuch", "--profile", "denon")

    assert result.exit_code == 2, result.output
    assert seen == []


def test_models_table_shows_retirement_provenance() -> None:
    out = _invoke("list").output
    assert "retirement dates: static" in out


_IMAGE_PROVIDERS = {
    "NARWHAL": ["flow", "gemini"],
    "BELUGA_THINKING_MED": ["flow", "gemini"],
    "GEM_PIX_2": ["gemini"],
    "HARBOR_SEAL": ["flow", "gemini"],
}


def test_image_models_name_the_providers_that_serve_them() -> None:
    from gflow_cli.mcp.tools import gflow_list_models

    for catalog in (build_catalog(), asyncio.run(gflow_list_models())):
        providers = {m["name"]: m["providers"] for m in catalog["image"]["models"]}
        assert providers == _IMAGE_PROVIDERS


def test_models_table_and_show_name_the_gemini_provider() -> None:
    from gflow_cli.cli import main

    listed = CliRunner().invoke(main, ["models", "list"], env={"COLUMNS": "80"})
    shown = CliRunner().invoke(main, ["models", "show", "nano2"], env={"COLUMNS": "200"})

    assert listed.exit_code == 0 and shown.exit_code == 0, listed.output + shown.output
    text = " ".join(listed.output.split())
    assert "also through --provider gemini: NARWHAL" in text
    assert "only through --provider gemini: GEM_PIX_2" in text
    assert "retirement dates are Flow's" in text
    assert "providers" in shown.output and "flow, gemini" in shown.output
    assert "retires on (Flow)" in shown.output


@pytest.mark.parametrize("name", ["omni-flash", "veo-fast", "veo-quality", "image4"])
def test_a_retired_model_is_not_offered_and_show_says_why(name: str) -> None:
    """#2068: the catalog lists no model Flow has retired; asking for one says so."""
    listed = [a for e in _entries(build_catalog()) for a in e["aliases"]]
    assert name not in listed
    assert "Flow has retired" in _unknown(name)


@pytest.mark.parametrize(
    ("command", "retired"),
    [
        (["image", "t2i"], ("nano-pro", "image4", "imagen4")),
        (["video", "t2v"], ("omni-flash", "veo-fast", "veo-quality")),
    ],
)
def test_a_generation_command_offers_only_live_models(
    command: list[str], retired: tuple[str, ...]
) -> None:
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, [*command, "a cat", "--model", "bogus"])
    assert result.exit_code == 2, result.output
    offered = result.output.split("is not one of")[1]
    assert not [r for r in retired if f"'{r}'" in offered]
