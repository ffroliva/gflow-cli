@e2e @e2e_auth
Feature: Flow's first-run consent dialog is cleared before a project is created
  On a first-run profile the migrated projects page shows Flow's onboarding/consent
  dialog. Its backdrop takes the click aimed at "New project", so project creation
  reported selector drift without sending anything. The privacy step's forward control
  stays disabled until its notice is scrolled to the end - a gate only a real browser can
  prove, since it is the browser's own scroll behaviour on the dialog's scroll region.

  Background:
    Given a real browser whose Flow requests are served locally, spending nothing

  @e2e @e2e_auth
  Scenario: a project is created while the consent notice covers New project
    Given the projects page serves the consent notice over the New project button
    When gflow creates a project
    Then the project is created and exactly one create request was sent
    And the notice was handled before that request, without touching Sign out or the opt-ins

  @e2e @e2e_auth
  Scenario: the browser transport clears the consent notice before its New project sweep
    Given the projects page serves the consent notice over the New project button
    When the browser transport enters a new project
    Then the notice was handled before the New project click, without touching Sign out or the opt-ins

  @e2e @e2e_auth
  Scenario: a project is created on the redesigned home when the consent notice covers the projects tab
    Given the redesigned home hydrates with the consent notice over the projects tab
    When gflow creates a project
    Then the project is created and exactly one create request was sent
    And the notice was handled before selecting the projects tab and creating, without touching Sign out or the opt-ins

  @e2e @e2e_auth
  Scenario: a project is created when each consent step animates out before the next step appears
    Given the projects page serves a slow-transitioning consent notice over the New project button
    When gflow creates a project
    Then the project is created and exactly one create request was sent
    And the notice was handled before that request, without touching Sign out or the opt-ins

  @e2e @e2e_auth
  Scenario: a notice that never enables leaves the failure to the existing diagnostics
    Given the projects page serves a notice that never enables over the New project button
    When gflow creates a project
    Then no create request is sent and the failure names the covered button
