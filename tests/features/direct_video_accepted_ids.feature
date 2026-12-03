@e2e @e2e_video
Feature: An accepted direct video that fails before it is saved names the accepted media
  On the direct transport gflow sends one billed video submit, then polls, reads and
  downloads the clip. Once Flow has accepted the submit, any failure that ends the run may
  follow a charge, so the error names the accepted media id, reads charged "maybe",
  next_action "reconcile", and is never retried. The named id is the clip Flow made:
  `gflow data download` saves it without a new submit.

  Scenario: The CLI names the accepted media when saving fails after Flow accepted
    Given a profile on the direct transport with no credit cap
    When "gflow video t2v" at the measured direct key fails with an untyped error while saving
    Then the error names one accepted media id, charged "maybe" and next_action "reconcile"
    And exactly one video submit was accepted
    And "gflow data download" of that media id saves an mp4

  Scenario: The MCP tool names the accepted media when saving fails after Flow accepted
    Given a profile on the direct transport with no credit cap
    When "gflow_generate_video" at the measured direct key fails with an untyped error while saving
    Then the error names one accepted media id, charged "maybe" and next_action "reconcile"
    And exactly one video submit was accepted
    And "gflow data download" of that media id saves an mp4
