@e2e @e2e_auth
Feature: Prompt typing recovers cleanly when Flow's late changelog steals focus
  On flow.google.com, Flow's "What's new" changelog dialog (#changelog-dialog) can open
  just after the prompt box receives focus and pull keyboard focus to its cdkfocusinitial
  button during keyboard.insert_text (#1939). Across replace mode, ancestor-scoped extend
  mention chips, and scoped local video edit composers, insert_prompt_text dismisses the
  dialog through cdkfocusinitial only, refocuses the same editor, preserves chips and
  multiline paragraphs, and refuses if the text still does not match.

  @e2e @e2e_auth
  Scenario: replace mode recovers multiline text when the changelog steals focus
    Given a real Chromium composer page where the changelog dialog steals focus on typing
    When MigratedComposer sends a multiline replace prompt
    Then the changelog was dismissed through its initial-focus button only
    And the main composer holds both lines of the prompt

  @e2e @e2e_auth
  Scenario: extend append mode excludes ancestor-scoped mention chips and recovers multiline text
    Given a real Chromium extend page holding a mention chip touching the caret where the changelog steals focus
    When insert_prompt_text appends a multiline prompt into the extend box
    Then the extend mention chip stays attached untouched
    And the extend box holds the multiline prompt without chip leakage

  @e2e @e2e_auth
  Scenario: scoped local video edit binds readback and refocus to the main composer ignoring an earlier decoy editor
    Given a real Chromium local-edit page with an earlier decoy editor and a chip where the changelog steals focus
    When MigratedComposer appends a multiline prompt scoped to MAIN_COMPOSER_SELECTOR
    Then the decoy editor remains unchanged
    And _require_prompt accepts the multiline prompt on MAIN_COMPOSER_SELECTOR
