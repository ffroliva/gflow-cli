@e2e @e2e_auth
Feature: The reply wait ends when Flow's agent composer shows its error row (#2168)
  Flow's agent-centric composer can answer a submit with an error row ("Something went wrong,
  please try again") and send no reply for the run. The wait ends on that row instead of
  sitting out the reply budget, and reports the run as possibly billed, as a timeout does.

  Scenario: An error row that appears after the click ends the wait
    Given a composer page that shows its error row after the submit click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as possibly billed, to reconcile, with the composer error

  Scenario: An error row left from an earlier run is not this run's error
    Given a composer page that already shows an error row before the click
    When the run waits for a reply with a 3 second budget
    Then the wait sits out its budget

  Scenario: A page that closes still reports the closed page
    Given a composer page that closes after the submit click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as a closed page
