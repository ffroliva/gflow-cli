@e2e @e2e_auth
Feature: A missing title reply after project creation (#1784)
  Scenario: The saved project is still available
    Given readback opens the same project
    When Flow confirms creation and drops the title reply
    Then the created project is returned with its saved title
    And only one create and one rename were attempted

  Scenario: Readback redirects to a different project
    Given readback opens a different project
    When Flow confirms creation and drops the title reply
    Then the response asks to reconcile without a generation charge
    And only one create and one rename were attempted
