@e2e @e2e_tts
Feature: Narration can be assembled into a local video
  Scenario: Installed CLI narration produces an audible voiceover
    Given a synthetic local silent clip
    When the installed CLI creates narration audio
    And the installed CLI assembles the clip with the narration voiceover
    Then the assembled output contains non-silent voice audio
    And native word timings match the saved narration

  Scenario: MCP narration remains available in no-spend mode and produces audible voiceover
    Given a synthetic local silent clip
    When the installed MCP tool creates narration audio in no-spend mode
    And the installed CLI assembles the clip with the MCP narration voiceover
    Then the assembled output contains non-silent voice audio

  Scenario: Deprecated CLI narration name still produces an audible voiceover
    Given a synthetic local silent clip
    When the installed CLI creates narration audio with the deprecated name
    And the installed CLI assembles the clip with the narration voiceover
    Then the assembled output contains non-silent voice audio
