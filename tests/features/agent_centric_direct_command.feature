@e2e @e2e_auth
Feature: Direct generation unlocks on Flow's agent-centric composer via slash commands
  On Flow's 2026-12-15 agent-centric layout, the classic settings trigger mounts hidden
  and no Agent mode toggle exists. Typing "/" opens flow-direct-command-menu, mounting
  flow-direct-command-chip and revealing the settings trigger while local uploads move into
  flow-add-menu-popover-content instead of the nav rail's "+" controls (#2109).

  Background:
    Given a real browser serving the agent-centric project page locally, spending nothing

  @e2e @e2e_auth
  Scenario: ensure_editor and settings unlock via /image, /video, and /animate
    When gflow enters the agent-centric project and switches between image, video, and animate commands
    Then the settings trigger becomes visible for each command chip
    And the legacy mode radio is skipped while settings apply cleanly

  @e2e @e2e_auth
  Scenario: One capped video checks the quote without opting into uncapped sends
    When gflow requests one video with a 1-credit cap and the composer opt-in unset
    Then the 24-credit quote stops the request before prompt entry

  @e2e @e2e_auth
  Scenario: local upload avoids the agent-centric nav rail and opens the popover file chooser
    When gflow opens the upload chooser on the agent-centric project
    Then the file chooser opens from the add-menu popover without clicking the nav rail

  @e2e @e2e_auth
  Scenario: consecutive uploads wait for the add button Angular remounts after each attachment
    When gflow uploads three local references while the prompt box remounts its add button after each one
    Then every upload opens the file chooser from the add-menu popover
