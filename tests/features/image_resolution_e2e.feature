@e2e @e2e_auth
Feature: Nano Banana 3's 1k/2k resolution radio in the image settings pane (#1985)
  Flow's image settings pane for Nano Banana 3 renders a second radio group, right after the
  model picker, holding exactly two icon-free radios whose text is the token `1k` / `2k`
  (spike 2026-12-12; its group label is translated, so it is never read). The pane is served
  from a local page in a real browser, in that shape: no account, no credits, nothing sent.

  Scenario: 1k is chosen by its token and read back
    Given the Nano Banana 3 image settings pane with "2k" checked
    When the driver binds the image resolution "1k"
    Then the "1k" radio is checked
    And nothing is raised

  Scenario: 2k is chosen by its token and read back
    Given the Nano Banana 3 image settings pane with "1k" checked
    When the driver binds the image resolution "2k"
    Then the "2k" radio is checked
    And nothing is raised

  Scenario: The count and thinking-level groups are never taken for it
    Given the Nano Banana 3 image settings pane with "2k" checked
    When the driver binds the image resolution "1k"
    Then the thinking-level and count groups are unchanged
    And nothing is raised

  Scenario: A pane without the group fails before any click
    Given the Nano 2 image settings pane with no resolution group
    When the driver binds the image resolution "1k"
    Then it fails with exit 11 naming that no resolution control is rendered
    And no radio was clicked
