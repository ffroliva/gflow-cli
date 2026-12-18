Feature: Generate sound effects from a plan file
  `gflow audio generate PLAN` generates each sound of a TOML plan through a
  sound-generation provider (ElevenLabs), keeps files that already exist, caps the
  provider cost it spends, and records every sound's provenance in manifest.json.

  Scenario: A malformed plan is refused before any request
    Given a sound plan with a sound whose seconds is "abc"
    When I run audio generate on the plan
    Then the command exits 11
    And no provider request is sent

  Scenario: A length outside the provider's range is refused before any request
    Given a sound plan with sounds "door:2" and "storm:45"
    And the provider has a configured key
    When I run audio generate on the plan
    Then the command exits 11
    And no provider request is sent

  Scenario: A dry run needs no key and reports the seconds to generate
    Given a sound plan with sounds "door:2" and "wind:3"
    And no provider key is configured
    When I run audio generate on the plan with "--dry-run --json"
    Then the command exits 0
    And the JSON report lists "door" as "planned"
    And the JSON report lists "wind" as "planned"
    And the JSON report gives 5.0 seconds to generate
    And no provider request is sent

  Scenario: An existing file is kept and only the missing sound is generated
    Given a sound plan with sounds "door:2" and "wind:3"
    And the provider has a configured key
    And the sound file "door.mp3" already exists
    When I run audio generate on the plan with "--json"
    Then the command exits 0
    And the JSON report lists "door" as "kept"
    And the JSON report lists "wind" as "made"
    And 1 provider request is sent

  Scenario: The credit cap halts the run before the request that would exceed it
    Given a sound plan with sounds "door:2" and "wind:3"
    And the provider has a configured key
    When I run audio generate on the plan with "--max-credits 30 --json"
    Then the command exits 45
    And the JSON report lists "door" as "made"
    And the JSON report lists "wind" as "skipped"
    And 1 provider request is sent

  Scenario: An authentication refusal halts the run
    Given a sound plan with sounds "door:2" and "wind:3"
    And the provider refuses the key
    When I run audio generate on the plan with "--json"
    Then the command exits 11
    And the JSON report lists "door" as "failed"
    And the JSON report lists "wind" as "skipped"
    And 1 provider request is sent
    And the output omits the key

  Scenario: The manifest records the provenance of a made sound
    Given a sound plan with the single sound "door:2"
    And the provider has a configured key
    When I run audio generate on the plan
    Then the command exits 0
    And the manifest records "door" with source "elevenlabs" and cost 20

  Scenario: A Flow Music plan refuses without --allow-public-clips and plans 5 credits when allowed
    Given a Flow Music plan with the single sound "cue:30"
    When I run audio generate on the plan with "--dry-run --json"
    Then the command exits 11
    When I run audio generate on the plan with "--dry-run --allow-public-clips --json"
    Then the command exits 0
    And the JSON report lists "cue" as "planned"
    And the JSON report gives 30.0 seconds to generate
