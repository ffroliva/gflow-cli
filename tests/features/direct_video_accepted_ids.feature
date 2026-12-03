@e2e @e2e_video
Feature: An accepted direct video that fails before it is saved names the accepted media
  On the direct transport gflow sends one billed video submit, then polls, reads and
  downloads the clip. Once Flow has accepted the submit, a failure that ends the run may
  follow a charge, so the error names the accepted media id and is never retried. For the
  unexpected save failure these scenarios inject, it reads charged "maybe" and next_action
  "reconcile"; a user action such as "reauth" and a known charge "yes" are kept as they
  are. The named id is the clip Flow made: `gflow data download` saves it without a new
  submit.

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

  Scenario: The CLI names the accepted media when Flow's composer fails to save the clip
    Given a profile with a credit cap that routes the video to Flow's composer
    When "gflow video t2v" at the measured key with a credit cap fails with an untyped error while the composer saves it
    Then the error names one accepted media id, charged "maybe" and next_action "reconcile"
    And "gflow data download" of that media id saves an mp4
