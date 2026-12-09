"""Unit tests for MovieManifest and MovieState (movie_manifest.py)."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from gflow_cli.composition import Scene, StyleSpec
from gflow_cli.display_names import NameRuleError
from gflow_cli.errors import ConfigurationError
from gflow_cli.movie_manifest import (
    CharacterState,
    MovieManifest,
    MovieState,
    SceneState,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_toml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "movie.toml"
    p.write_text(content, encoding="utf-8")
    return p


_REFERENCE_EXAMPLE = Path(__file__).resolve().parents[2] / "examples/story-from-reference"


def _export_reference_story(
    story: Path, output: Path, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - local example script and fixture
        [
            sys.executable,
            str(_REFERENCE_EXAMPLE / "export_movie.py"),
            str(story),
            str(output),
        ],
        check=check,
        capture_output=True,
        text=True,
    )


def test_reference_story_exports_the_checked_in_manifest(tmp_path: Path) -> None:
    output = tmp_path / "movie.toml"
    _export_reference_story(_REFERENCE_EXAMPLE / "story.json", output)
    assert output.read_bytes() == (_REFERENCE_EXAMPLE / "movie.toml").read_bytes()
    assert [scene.duration for scene in MovieManifest.from_toml_path(output).scenes] == [4, 6, 8, 6]


def test_reference_story_edits_round_trip_to_the_manifest(tmp_path: Path) -> None:
    story = json.loads((_REFERENCE_EXAMPLE / "story.json").read_text(encoding="utf-8"))
    story["project"] = "edited-project"
    story["style"] = {"palette": "ochre and blue"}
    shot = story["shots"][0]
    shot.pop("model")
    shot.update(
        camera='Slide past the "edge".',
        lighting="Warm light",
        negative="No text",
        instructions={"card": [{"title": "Tone", "text": "Keep the shot quiet", "enabled": False}]},
    )
    edited = tmp_path / "story.json"
    edited.write_text(json.dumps(story), encoding="utf-8")
    output = tmp_path / "out" / "movie.toml"

    _export_reference_story(edited, output)

    manifest = MovieManifest.from_toml_path(output)
    scene = manifest.scenes[0]
    assert manifest.project == "edited-project"
    assert manifest.style.look == story["look"]
    assert manifest.style.palette == "ochre and blue"
    assert (scene.camera, scene.lighting, scene.negative) == (
        'Slide past the "edge".',
        "Warm light",
        "No text",
    )
    assert scene.model is None
    exported = tomllib.loads(output.read_text(encoding="utf-8"))["scenes"][0]
    assert exported["instructions"] == shot["instructions"]
    assert {"inspired_by", "narration"}.isdisjoint(exported)


@pytest.mark.parametrize(
    ("edit", "error"),
    [
        ({"shots": [{"id": "s1", "action": "Pan right", "camrea": "slow pan"}]}, "camrea"),
        ({"style": {"look": "ink illustration"}}, "Use one look value"),
    ],
)
def test_reference_story_rejects_invalid_edits_before_writing(
    tmp_path: Path, edit: dict[str, object], error: str
) -> None:
    story = json.loads((_REFERENCE_EXAMPLE / "story.json").read_text(encoding="utf-8"))
    story.update(edit)
    edited = tmp_path / "story.json"
    edited.write_text(json.dumps(story), encoding="utf-8")
    output = tmp_path / "movie.toml"
    output.write_text("keep the existing export", encoding="utf-8")

    result = _export_reference_story(edited, output, check=False)

    assert result.returncode == 2
    assert error in result.stderr
    assert output.read_text(encoding="utf-8") == "keep the existing export"


_MINIMAL_TOML = """\
title = "Test Film"
project = "proj-abc"

[[scenes]]
id = "s1"
action = "A quiet forest at dawn"
"""

_FULL_TOML = """\
schema_version = 1
title = "Full Film"
project = "proj-xyz"
output_dir = "./out/full"

[style]
look = "ink"
negative = "no text"

[[characters]]
name = "Alice"
appearance = "red curly hair"
voice = "alnilam"
  [characters.variants]
  white = "solid white"

[[characters]]
name = "Bob"
appearance = "grey beard"

[[scenes]]
id = "intro"
action = "Establishing shot"
framing = "wide"
aspect = "16:9"
duration = 8
# omni-flash, not veo-lite: this fixture pins "a scene carrying BOTH a model and
# a duration", and omni-flash is the only model that renders a duration control.
# With veo-lite it pinned the #634 crash as valid — the same entrenchment #635
# describes for the chain manifest, and the same swap #632 made for the MCP test.
model = "omni-flash"

[[scenes]]
id = "alice-arrives"
action = "Alice walks in"
characters = ["Alice"]
variant = "white"
speaker = "Alice"
line = "Hi"
aspect = "16:9"
duration = 6

[[scenes]]
id = "close-up"
action = "Alice and Bob smile"
framing = "close-up"
characters = ["Alice", "Bob"]

[assemble]
output = "./out/full/final.mp4"
"""


# ---------------------------------------------------------------------------
# MovieManifest — valid inputs
# ---------------------------------------------------------------------------


class TestMovieManifestValid:
    def test_minimal_parses(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, _MINIMAL_TOML)
        m = MovieManifest.from_toml_path(path)
        assert m.title == "Test Film"
        assert m.project == "proj-abc"
        assert isinstance(m.style, StyleSpec)
        assert len(m.characters) == 0
        assert len(m.scenes) == 1
        assert m.scenes[0].id == "s1"
        assert m.scenes[0].action == "A quiet forest at dawn"
        assert m.scenes[0].aspect == "16:9"
        assert m.assemble is None
        assert m.output_dir is None
        assert m.continuity == "independent"

    def test_full_parses(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, _FULL_TOML)
        m = MovieManifest.from_toml_path(path)
        assert m.title == "Full Film"
        assert m.output_dir == "./out/full"
        assert m.style.look == "ink"
        assert m.style.negative == "no text"
        assert len(m.characters) == 2
        assert m.characters["Alice"].appearance == "red curly hair"
        assert m.characters["Alice"].voice == "alnilam"
        assert m.characters["Alice"].variants["white"] == "solid white"
        assert m.characters["Bob"].appearance == "grey beard"
        assert len(m.scenes) == 3
        assert m.scenes[1].characters == ("Alice",)
        assert m.scenes[1].variant == "white"
        assert m.scenes[1].dialogue[0].speaker == "Alice"
        assert m.scenes[1].dialogue[0].line == "Hi"
        assert m.scenes[2].characters == ("Alice", "Bob")
        assert m.assemble is not None
        assert m.assemble.output == "./out/full/final.mp4"

    def test_parse_full_scene_clip_manifest(self, tmp_path: Path) -> None:
        m = MovieManifest.from_toml_path(
            _write_toml(
                tmp_path,
                """
schema_version = 1
title = "T"
project = "p"

[style]
look = "ink"
negative = "no text"

[[characters]]
name = "Stickman"
appearance = "round head"
voice = "alnilam"
  [characters.variants]
  white = "solid white"

[[scenes]]
id = "s1"
framing = "wide"
action = "walks"
characters = ["Stickman"]
variant = "white"
speaker = "Stickman"
line = "Hi"
duration = 8
""",
            )
        )
        assert isinstance(m.style, StyleSpec) and m.style.look == "ink"
        assert m.characters["Stickman"].voice == "alnilam"
        assert m.characters["Stickman"].variants["white"] == "solid white"
        s = m.scenes[0]
        assert isinstance(s, Scene) and s.id == "s1" and s.framing == "wide"
        assert s.characters == ("Stickman",) and s.variant == "white"
        assert s.dialogue[0].speaker == "Stickman" and s.dialogue[0].line == "Hi"

    def test_scene_defaults(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            'title = "T"\nproject = "p"\n[[scenes]]\nid = "s"\naction = "x"\n',
        )
        s = MovieManifest.from_toml_path(path).scenes[0]
        assert s.aspect == "16:9"
        assert s.duration is None
        assert s.model is None
        assert s.characters == ()
        assert s.dialogue == ()

    def test_character_model_defaults_to_nano2(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nappearance = "y"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        c = MovieManifest.from_toml_path(path).characters["X"]
        assert c.model == "nano2"

    def test_instructions_parsing(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            """
title = "Instructions Film"
project = "proj-123"

[instructions]
[[instructions.card]]
title = "Crayon drawing"
text = "crayon style look"
ref = "./crayon.png"
enabled = true

[[instructions.card]]
title = "Retro look"
text = "seventies polaroid"
enabled = false

[[scenes]]
id = "s1"
action = "walks"
[scenes.instructions]
disable = ["Crayon drawing"]
[[scenes.instructions.card]]
title = "Atmosphere"
text = "dense fog"
ref = ["./fog.png"]
""",
        )
        m = MovieManifest.from_toml_path(path)
        assert len(m.instructions) == 2
        assert m.instructions[0].title == "Crayon drawing"
        assert m.instructions[0].text == "crayon style look"
        assert m.instructions[0].ref == ("./crayon.png",)
        assert m.instructions[0].enabled is True
        assert m.instructions[1].title == "Retro look"
        assert m.instructions[1].enabled is False

        s = m.scenes[0]
        assert s.instructions is not None
        assert s.instructions.disable == ("Crayon drawing",)
        assert len(s.instructions.card) == 1
        assert s.instructions.card[0].title == "Atmosphere"
        assert s.instructions.card[0].ref == ("./fog.png",)

    def test_entity_identity_with_face_prompt(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nidentity = "entity"\nface_prompt = "a face"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        c = MovieManifest.from_toml_path(path).characters["X"]
        assert c.identity == "entity"
        assert c.face_prompt == "a face"

    def test_a_text_character_name_is_not_held_to_the_name_rule(self, tmp_path: Path) -> None:
        # Only an entity character is created in Flow (#1808); a text name is prompt words.
        name = "x" * 300
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                f'[[characters]]\nname = "{name}"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        assert name in MovieManifest.from_toml_path(path).characters

    def test_an_entity_character_name_is_held_to_the_name_rule(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                f'[[characters]]\nname = "{"x" * 300}"\nidentity = "entity"\n'
                'face_prompt = "a face"\n[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        manifest = MovieManifest.from_toml_path(path)  # parsing never refuses a name (#1808)
        with pytest.raises(NameRuleError) as info:
            manifest.check_new_character_names(set())
        assert info.value.member()["field"] == "characters[0].name"

    def test_a_character_the_state_recorded_resumes_whatever_its_name(self, tmp_path: Path) -> None:
        # A manifest written before the rule, whose entity Flow already holds, must still
        # reach its recorded (billed) scenes.
        name = "x" * 300
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                f'[[characters]]\nname = "{name}"\nidentity = "entity"\n'
                'face_prompt = "a face"\n[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        MovieManifest.from_toml_path(path).check_new_character_names({name})

    def test_a_blank_entity_character_name_takes_the_rules_required_error(
        self, tmp_path: Path
    ) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "  "\nidentity = "entity"\n'
                'face_prompt = "a face"\n[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        with pytest.raises(NameRuleError) as info:
            MovieManifest.from_toml_path(path).check_new_character_names(set())
        assert info.value.member() == {
            "field": "characters[0].name",
            "rule": "required",
            "limit": 1,
        }


# ---------------------------------------------------------------------------
# MovieManifest — invalid inputs
# ---------------------------------------------------------------------------


class TestMovieManifestInvalid:
    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="not found"):
            MovieManifest.from_toml_path(tmp_path / "nonexistent.toml")

    def test_toml_syntax_error_raises(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, "title = [unterminated")
        with pytest.raises(ConfigurationError, match="Failed to parse"):
            MovieManifest.from_toml_path(path)

    def test_missing_title_raises(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, 'project = "p"\n[[scenes]]\nid = "s"\naction = "x"\n')
        with pytest.raises(ConfigurationError, match="title"):
            MovieManifest.from_toml_path(path)

    def test_missing_project_raises(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, 'title = "T"\n[[scenes]]\nid = "s"\naction = "x"\n')
        with pytest.raises(ConfigurationError, match="project"):
            MovieManifest.from_toml_path(path)

    def test_no_scenes_raises(self, tmp_path: Path) -> None:
        path = _write_toml(tmp_path, 'title = "T"\nproject = "p"\n')
        with pytest.raises(ConfigurationError, match="scene"):
            MovieManifest.from_toml_path(path)

    def test_missing_action_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            'title = "T"\nproject = "p"\n[[scenes]]\nid = "s"\n',
        )
        with pytest.raises(ConfigurationError, match="action"):
            MovieManifest.from_toml_path(path)

    def test_unknown_framing_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="framing"):
            MovieManifest.from_toml_path(
                _write_toml(
                    tmp_path,
                    'title="T"\nproject="p"\n[[scenes]]\nid="s"\nframing="zoomy"\naction="x"\n',
                )
            )

    def test_speaker_must_be_in_characters(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="speaker"):
            MovieManifest.from_toml_path(
                _write_toml(
                    tmp_path,
                    """
title="T"
project="p"
[[characters]]
name="A"
appearance="a"
[[scenes]]
id="s"
action="x"
characters=["A"]
speaker="B"
line="hi"
""",
                )
            )

    def test_shorthand_rejected_for_multi_character(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError, match="per-character"):
            MovieManifest.from_toml_path(
                _write_toml(
                    tmp_path,
                    """
title="T"
project="p"
[[characters]]
name="A"
appearance="a"
[[characters]]
name="B"
appearance="b"
[[scenes]]
id="s"
action="x"
characters=["A","B"]
variant="white"
""",
                )
            )

    def test_invalid_aspect_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            ('title = "T"\nproject = "p"\n[[scenes]]\nid = "s"\naction = "x"\naspect = "4:3"\n'),
        )
        with pytest.raises(ConfigurationError, match="aspect"):
            MovieManifest.from_toml_path(path)

    def test_invalid_duration_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            ('title = "T"\nproject = "p"\n[[scenes]]\nid = "s"\naction = "x"\nduration = 7\n'),
        )
        with pytest.raises(ConfigurationError, match="duration"):
            MovieManifest.from_toml_path(path)

    def test_duplicate_character_name_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "Alice"\nappearance = "x"\n'
                '[[characters]]\nname = "Alice"\nappearance = "y"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match=r"characters\[1\]\.name repeats") as info:
            MovieManifest.from_toml_path(path)
        assert "Alice" not in str(info.value)  # an unchecked name is never quoted (#1808)

    def test_a_variant_error_never_quotes_an_entity_name(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "SECRET-NAME"\nidentity = "entity"\n'
                'face_prompt = "a face"\n'
                '[[scenes]]\nid = "s"\naction = "z"\ncharacters = ["SECRET-NAME"]\n'
                'speaker = "SECRET-NAME"\n'
                'line = "hi"\nvariant = "coat"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="is not a variant") as info:
            MovieManifest.from_toml_path(path)
        assert "SECRET-NAME" not in str(info.value)

    def test_duplicate_scene_id_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[scenes]]\nid = "s"\naction = "x"\n'
                '[[scenes]]\nid = "s"\naction = "y"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="Duplicate scene"):
            MovieManifest.from_toml_path(path)

    def test_unknown_character_in_scene_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[scenes]]\nid = "s"\naction = "x"\n'
                'characters = ["Ghost"]\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="unknown character"):
            MovieManifest.from_toml_path(path)

    def test_entity_identity_without_face_prompt_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nidentity = "entity"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="face_prompt"):
            MovieManifest.from_toml_path(path)

    def test_entity_identity_with_variants_raises(self, tmp_path: Path) -> None:
        # #724: a variant is a text delta; on an entity it fights the body reference.
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nidentity = "entity"\nface_prompt = "a face"\n'
                '[characters.variants]\ncoat = "a heavy coat"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match=r"characters\[0\].*variants") as exc:
            MovieManifest.from_toml_path(path)
        # `movie run` prints only str(exc), so the fix must be in the message itself.
        for text in (str(exc.value), exc.value.remediation_hint):
            assert "face_prompt" in text
            assert "body_prompt" in text

    def test_text_identity_with_variants_still_parses(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nappearance = "y"\n'
                '[characters.variants]\ncoat = "a heavy coat"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        m = MovieManifest.from_toml_path(path)
        assert m.characters["X"].variants == {"coat": "a heavy coat"}

    def test_invalid_character_model_raises(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "X"\nappearance = "y"\nmodel = "imagen4"\n'
                '[[scenes]]\nid = "s"\naction = "z"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="model"):
            MovieManifest.from_toml_path(path)

    def test_unknown_variant_rejected(self, tmp_path: Path) -> None:
        path = _write_toml(
            tmp_path,
            (
                'title = "T"\nproject = "p"\n'
                '[[characters]]\nname = "A"\nappearance = "a"\n'
                '[[scenes]]\nid = "s"\naction = "x"\ncharacters = ["A"]\nvariant = "blue"\n'
            ),
        )
        with pytest.raises(ConfigurationError, match="variant"):
            MovieManifest.from_toml_path(path)


# ---------------------------------------------------------------------------
# MovieState
# ---------------------------------------------------------------------------


class TestMovieState:
    def test_empty_state_for_missing_file(self, tmp_path: Path) -> None:
        path = tmp_path / "movie-state.json"
        state = MovieState.load(path, title="T", project="p")
        assert state.characters == {}
        assert state.scenes == {}

    def test_version_is_2(self) -> None:
        assert MovieState.VERSION == 2

    def test_save_and_reload(self, tmp_path: Path) -> None:
        path = tmp_path / "movie-state.json"
        state = MovieState(title="T", project="p")
        state.characters["Alice"] = CharacterState(
            entity_id="ent-1",
            image_paths=["/path/to/face.png", None],
        )
        state.scenes["s1"] = SceneState(
            media_id="media-1",
            flow_operation_id="op-1",
            local_path="/out/video.mp4",
            status="completed",
        )
        state.save(path)
        assert path.exists()

        loaded = MovieState.load(path, title="T", project="p")
        assert "Alice" in loaded.characters
        assert loaded.characters["Alice"].entity_id == "ent-1"
        assert loaded.characters["Alice"].image_paths == ["/path/to/face.png", None]
        assert "s1" in loaded.scenes
        assert loaded.scenes["s1"].media_id == "media-1"
        assert loaded.scenes["s1"].flow_operation_id == "op-1"
        assert loaded.scenes["s1"].status == "completed"

    def test_corrupted_state_file_is_refused(self, tmp_path: Path) -> None:
        """Read as empty, a torn state file would re-bill every scene (#1459)."""
        from gflow_cli.errors import ConfigurationError

        path = tmp_path / "movie-state.json"
        path.write_text("not json{{", encoding="utf-8")
        with pytest.raises(ConfigurationError, match="cannot be read"):
            MovieState.load(path, title="T", project="p")

    def test_state_path_for(self, tmp_path: Path) -> None:
        manifest = tmp_path / "my-film.toml"
        assert MovieState.state_path_for(manifest) == tmp_path / "my-film-state.json"

    def test_save_creates_parent_dirs(self, tmp_path: Path) -> None:
        nested = tmp_path / "a" / "b" / "state.json"
        state = MovieState(title="T", project="p")
        state.save(nested)
        assert nested.exists()

    def test_scene_state_failed_status(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        state = MovieState(title="T", project="p")
        state.scenes["scene-x"] = SceneState(
            media_id="",
            flow_operation_id=None,
            local_path=None,
            status="failed",
        )
        state.save(path)
        loaded = MovieState.load(path, title="T", project="p")
        assert loaded.scenes["scene-x"].status == "failed"

    def test_scene_state_consistency_method_round_trips(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="m",
            flow_operation_id="op",
            local_path="/out/v.mp4",
            status="completed",
            consistency_method="entity",
        )
        state.save(path)
        loaded = MovieState.load(path, title="T", project="p")
        assert loaded.scenes["s1"].consistency_method == "entity"

    def test_scene_state_consistency_method_defaults_for_old_file(self, tmp_path: Path) -> None:
        # A pre-P2 state file with no consistency_method key loads as "text".
        path = tmp_path / "old-state.json"
        path.write_text(
            '{"version": 2, "title": "T", "project": "p", "characters": {}, '
            '"scenes": {"s1": {"media_id": "m", "flow_operation_id": null, '
            '"local_path": null, "status": "completed"}}}',
            encoding="utf-8",
        )
        loaded = MovieState.load(path, title="T", project="p")
        assert loaded.scenes["s1"].consistency_method == "text"


# --------------------------------------------------------------------------- #
# #634 — duration x model is validated at PARSE time, not at spend time
# --------------------------------------------------------------------------- #
_SCENE_HEAD = 'title = "T"\nproject = "p"\n\n[[scenes]]\nid = "s"\naction = "x"\n'


def test_movie_duration_10_with_veo_model_raises(tmp_path: Path) -> None:
    """10s duration is only available for omni-flash — Veo models cap at 8s."""
    path = _write_toml(tmp_path, _SCENE_HEAD + 'model = "veo-lite"\nduration = 10\n')
    with pytest.raises(ConfigurationError, match="caps at 8s"):
        MovieManifest.from_toml_path(path)


def test_movie_duration_with_veo_lite_is_accepted(tmp_path: Path) -> None:
    """Veo 3.1 models support 4s, 6s, and 8s durations."""
    for model in ("veo-lite", "veo-lite-lp"):
        for dur in (4, 6, 8):
            path = _write_toml(tmp_path, _SCENE_HEAD + f'model = "{model}"\nduration = {dur}\n')
            assert MovieManifest.from_toml_path(path).scenes[0].duration == dur


def test_movie_duration_with_omni_flash_is_accepted(tmp_path: Path) -> None:
    """Negative control: omni-flash DOES render a duration control, so the guard
    must not blanket-ban duration the way chains legitimately do."""
    path = _write_toml(tmp_path, _SCENE_HEAD + 'model = "omni-flash"\nduration = 4\n')
    assert MovieManifest.from_toml_path(path).scenes[0].duration == 4


def test_movie_duration_without_model_is_accepted(tmp_path: Path) -> None:
    """Negative control: no model means Flow's sticky UI default, unknowable
    here, so this stays unguarded BY DESIGN — as t2v/r2v were left after #632."""
    path = _write_toml(tmp_path, _SCENE_HEAD + "duration = 4\n")
    assert MovieManifest.from_toml_path(path).scenes[0].duration == 4


def test_movie_unknown_model_alias_raises_at_parse(tmp_path: Path) -> None:
    """Same class of defect: the alias was only checked to be a *string*, so a
    typo reached `VideoModel.from_cli` inside the render loop and crashed
    mid-spend. Resolve it while parsing instead."""
    path = _write_toml(tmp_path, _SCENE_HEAD + 'model = "veo-lightning"\n')
    with pytest.raises(ConfigurationError, match="model"):
        MovieManifest.from_toml_path(path)


def test_movie_float_duration_with_veo_model_still_parses(tmp_path: Path) -> None:
    """Regression control: `4.0 in {4, 6, 8, 10}` is True, so a float slips past
    the VALUE check — but Scene.duration only keeps ints, so such a manifest used
    to render with the duration silently unset. Guarding the RAW value would have
    turned that into a hard error. The guard tests the coerced value instead."""
    path = _write_toml(tmp_path, _SCENE_HEAD + 'model = "veo-lite"\nduration = 4.0\n')
    assert MovieManifest.from_toml_path(path).scenes[0].duration is None


def test_movie_omni12_long_duration_is_explicit(tmp_path: Path) -> None:
    path = _write_toml(tmp_path, _SCENE_HEAD + 'model = "omni-1.2-flash"\nduration = 15\n')
    assert MovieManifest.from_toml_path(path).scenes[0].duration == 15
    for model in ('model = "omni-flash"\n', ""):
        path = _write_toml(tmp_path, _SCENE_HEAD + model + "duration = 15\n")
        with pytest.raises(ConfigurationError):
            MovieManifest.from_toml_path(path)


# ---------------------------------------------------------------------------
# #1520 — reject unknown keys across all fixed-schema movie.toml tables
# ---------------------------------------------------------------------------

_BASE_TOML = 'title = "T"\nproject = "p"\n'
_MIN_SCENE = '[[scenes]]\nid = "s"\naction = "x"\n'


@pytest.mark.parametrize(
    ("toml_body", "expected_context", "expected_key"),
    [
        (f"{_BASE_TOML}bogus = 1\n{_MIN_SCENE}", "movie.toml", "bogus"),
        (
            f'{_BASE_TOML}[movie]\ncontinuity = "independent"\nextra = 1\n{_MIN_SCENE}',
            r"\[movie\]",
            "extra",
        ),
        (
            f'{_BASE_TOML}[assemble]\noutput = "out.mp4"\nunknown_opt = true\n{_MIN_SCENE}',
            r"\[assemble\]",
            "unknown_opt",
        ),
        (f'{_BASE_TOML}[style]\nlook = "ink"\nmoody = "dark"\n{_MIN_SCENE}', r"\[style\]", "moody"),
        (
            f'{_BASE_TOML}[style.variants.warm]\nsuffix = "warm"\nextra = "nope"\n{_MIN_SCENE}',
            r"\[style\.variants\.warm\]",
            "extra",
        ),
        (f"{_BASE_TOML}[instructions]\nunknown = 1\n{_MIN_SCENE}", r"\[instructions\]", "unknown"),
        (
            f'{_BASE_TOML}[[instructions.card]]\ntitle = "A"\ntext = "B"\nextra = 1\n{_MIN_SCENE}',
            r"instructions\.card\[0\]",
            "extra",
        ),
        (
            f'{_BASE_TOML}[[characters]]\nname = "A"\nappearance = "x"\n'
            f'persona = "p"\n{_MIN_SCENE}',
            r"characters\[0\]",
            "persona",
        ),
        (
            f'{_BASE_TOML}{_MIN_SCENE}initial_frame = "a.jpg"\nend_frame = "b.jpg"\n',
            r"scenes\[0\]",
            "initial_frame",
        ),
        (f"{_BASE_TOML}{_MIN_SCENE}count = 2\n", r"scenes\[0\]", "count"),
        (
            f"{_BASE_TOML}{_MIN_SCENE}[scenes.instructions]\nenabled = true\n",
            r"scenes\[0\]\.instructions",
            "enabled",
        ),
        (
            (
                f"{_BASE_TOML}{_MIN_SCENE}[scenes.instructions]\n"
                '[[scenes.instructions.card]]\ntitle = "C"\ntext = "D"\nbad = 1\n'
            ),
            r"scenes\[0\]\.instructions\.card\[0\]",
            "bad",
        ),
        (
            (
                f'{_BASE_TOML}[[characters]]\nname = "A"\nappearance = "x"\n'
                '[[scenes]]\nid = "s"\naction = "x"\ncharacters = ["A"]\n'
                '[[scenes.characters_detail]]\nname = "A"\nline = "hi"\nextra = "x"\n'
            ),
            r"scenes\[0\]\.characters_detail\[0\]",
            "extra",
        ),
    ],
)
def test_unknown_keys_rejected_with_allowed_fields_1520(
    tmp_path: Path, toml_body: str, expected_context: str, expected_key: str
) -> None:
    """#1520: fixed-schema movie.toml tables fail loudly on unknown keys with allowed fields."""
    path = _write_toml(tmp_path, toml_body)
    with pytest.raises(ConfigurationError, match=expected_context) as exc_info:
        MovieManifest.from_toml_path(path)
    msg = str(exc_info.value)
    assert expected_key in msg
    assert "allowed fields are:" in msg


def test_movie_and_characters_detail_table_validation_1520(tmp_path: Path) -> None:
    """[movie] and [[scenes.characters_detail]] reject wrong types cleanly and allow valid keys."""
    for bad_toml in (
        f'{_BASE_TOML}movie = "not-a-table"\n{_MIN_SCENE}',
        (
            f'{_BASE_TOML}[[characters]]\nname = "A"\nappearance = "x"\n'
            '[[scenes]]\nid = "s"\naction = "x"\ncharacters = ["A"]\ncharacters_detail = "bad"\n'
        ),
        (
            f'{_BASE_TOML}[[characters]]\nname = "A"\nappearance = "x"\n'
            '[[scenes]]\nid = "s"\naction = "x"\ncharacters = ["A"]\ncharacters_detail = [1]\n'
        ),
    ):
        with pytest.raises(ConfigurationError):
            MovieManifest.from_toml_path(_write_toml(tmp_path, bad_toml))

    valid_detail = (
        f'{_BASE_TOML}[[characters]]\nname = "A"\nappearance = "x"\n'
        '[[scenes]]\nid = "s"\naction = "x"\ncharacters = ["A"]\n'
        '[[scenes.characters_detail]]\nname = "A"\nline = "Hello"\n'
    )
    manifest = MovieManifest.from_toml_path(_write_toml(tmp_path, valid_detail))
    assert manifest.scenes[0].dialogue[0].speaker == "A"
    assert manifest.scenes[0].dialogue[0].line == "Hello"


def test_user_defined_style_and_character_variant_names_remain_valid_1520(tmp_path: Path) -> None:
    """Custom variant names under [style.variants] and [characters.variants] stay open."""
    toml = (
        f"{_BASE_TOML}"
        '[style.variants.noir_custom]\nsuffix = "Monochrome 16mm grain"\n'
        '[[characters]]\nname = "A"\nappearance = "x"\n'
        '[characters.variants]\nwinter_coat = "heavy wool coat"\n'
        '[[scenes]]\nid = "s"\naction = "x"\nstyle_variant = "noir_custom"\n'
    )
    manifest = MovieManifest.from_toml_path(_write_toml(tmp_path, toml))
    assert "noir_custom" in manifest.style.variants
    assert manifest.characters["A"].variants == {"winter_coat": "heavy wool coat"}


def test_movie_template_parses_under_strict_key_checks_1520(tmp_path: Path) -> None:
    """The built-in `gflow movie template` output must remain valid under strict key checks."""
    from gflow_cli.cli_movie import _TEMPLATE

    path = _write_toml(tmp_path, _TEMPLATE)
    manifest = MovieManifest.from_toml_path(path)
    assert manifest.title == "My Short Film"
