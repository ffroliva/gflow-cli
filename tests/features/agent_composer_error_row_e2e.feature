@e2e @e2e_auth
Feature: The reply wait ends when Flow's agent composer shows its error row (#2168)
  Flow's agent-centric composer can answer a submit with an error row ("Something went wrong,
  please try again") and send no reply for the run. The wait ends on that row instead of
  sitting out the reply budget, and reports the run as possibly billed, as a timeout does.
  A row already visible before the click is the earlier run's: a row counts only after the
  card has been seen without one.

  Scenario: An error row that appears after the click ends the wait
    Given a composer page that shows an error row 300 ms after the submit click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as possibly billed, to reconcile, with the composer error

  Scenario: An error row that appears at once after the click still ends the wait
    Given a composer page that shows an error row 0 ms after the submit click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as possibly billed, to reconcile, with the composer error

  Scenario: An error row left from an earlier run is not this run's error
    Given a composer page that already shows an error row before the click
    When the run waits for a reply with a 3 second budget
    Then the wait sits out its budget

  Scenario: An earlier error row that Flow renders again is not this run's error
    Given a composer page that renders its earlier error row again after the click and then replies
    When the run waits for a reply with a 30 second budget
    Then the run returns the reply

  Scenario: A new error row after the earlier one was cleared ends the wait
    Given a composer page that clears its earlier error row after the click and later shows a new one
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as possibly billed, to reconcile, with the composer error

  Scenario: A hidden error row ahead of the new one does not hide it
    Given a composer page with a hidden error row that adds a visible one after the click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as possibly billed, to reconcile, with the composer error

  Scenario: A reply that arrives with the error row is kept
    Given a composer page whose reply arrives as the error row appears
    When the run waits for a reply with a 30 second budget
    Then the run returns the reply

  Scenario: An error row after a reply whose body was lost does not end the run
    Given a composer page whose reply body is lost before the error row appears
    When the run waits for a reply with a 30 second budget
    Then the run is not ended by the composer error

  Scenario: A page that closes still reports the closed page
    Given a composer page that closes after the submit click
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 5 seconds
    And the run is reported as a closed page

  Scenario: Cancelling the run stops the watch
    Given a composer page that shows no error row
    When the run is cancelled while it waits for a reply
    Then the cancellation propagates and no watch task is left running
