@e2e @e2e_data
Feature: Checking a catalogued clip against Flow's own record spends zero credits (#897)
  gflow data media --check and gflow_check_media read the generation record of a clip
  already in the local catalog, without downloading it.

  Background:
    Given the newest successful video of the e2e profile in the local catalog

  Scenario: The CLI check reports a finished clip as generated and downloads nothing
    When I check the clip with "gflow data media --check --json"
    Then the CLI check reports the clip as "generated"
    And nothing was downloaded

  Scenario: The MCP check reports the same state as the CLI check
    When I check the clip with "gflow data media --check --json"
    And I check the clip with MCP tool "gflow_check_media"
    Then the MCP check reports the clip as "generated"
    And both checks report the same state
    And nothing was downloaded

  Scenario: A clip in Flow's Trash still reads as generated
    When I move the clip to Flow's Trash with "gflow media trash --yes --json"
    And I check the clip with "gflow data media --check --json"
    Then the CLI check reports the clip as "generated"
    And nothing was downloaded
