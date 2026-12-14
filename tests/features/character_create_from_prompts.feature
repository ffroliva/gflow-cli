@e2e @e2e_character
Feature: Generate a character from prompts on flow.google.com (#1587, #691)
  On an account Flow serves from flow.google.com the labs character routes are retired, so
  gflow generates a character in the character editor: on the draft page the portrait
  prompt creates the character and generates its face, then the name, personality, body and
  voice are set.
  Spike: scripts/dev/spike_migrated_character_face_prompt.py.

  Opt-in: GFLOW_CLI_E2E_RUN_CHARACTER=1 with GFLOW_CLI_E2E_PROFILE. Each scenario creates
  a fresh project with `gflow project create` (free) and leaves it, and its character,
  behind as a throwaway.
  Cost: image quota for each generated image (five in all; a bot-check refusal is retried once in a new project), no credits.

  Scenario: The CLI generates a character's face and body, then reads it back
    Given a throwaway project
    When the CLI generates "Prompted" from a face prompt and a body prompt with voice "aoede" and personality "warm, direct" with format_prompt and locale pt-BR
    Then the command returns 2 images
    And the catalog records a model for the generated character images
    And listing the project shows "Prompted" with voice "Aoede", 2 images and personality "warm, direct"

  Scenario: The MCP create tool generates a character from a face prompt
    Given a throwaway project
    When the MCP create tool generates "Prompted" from a face prompt with voice "aoede" and personality "warm, direct" with format_prompt and locale pt-BR
    Then the tool returns 1 image
    And listing the project shows "Prompted" with voice "Aoede", 1 image and personality "warm, direct"

  Scenario: The MCP create tool generates a character's face and body
    Given a throwaway project
    When the MCP create tool generates "Prompted" from a face prompt and a body prompt with voice "aoede" and personality "warm, direct" with format_prompt and locale pt-BR
    Then the tool returns 2 images
    And listing the project shows "Prompted" with voice "Aoede", 2 images and personality "warm, direct"

  Scenario: An option the editor does not drive is refused before anything is created
    Given a throwaway project
    When the CLI generates "Refused" from a face prompt with --model nanopro
    Then it exits 36 and the project holds no character
