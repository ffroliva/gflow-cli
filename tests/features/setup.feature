@e2e @e2e_auth
Feature: First-run setup

  Scenario: The owner opts in to Chrome sign-in
    Given a disposable gflow home with Chrome and a display
    When the owner accepts sign-in and skips assistants
    Then Chrome login succeeds once before diagnostics

  Scenario: The owner skips optional steps
    Given a disposable gflow home with Chrome and a display
    When the owner declines sign-in and skips assistants
    Then only diagnostics run and the home has no profiles
