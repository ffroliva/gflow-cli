@e2e @e2e_auth
Feature: gflow does not click Create after a submit already left the page (#2018)
  A stray Enter while the prompt is composed can submit the composer by itself. Flow may
  bill that submit, so gflow's own click would be a second one. The submit step therefore
  refuses its click once the watch has seen a submit, and reads `charged: maybe`, next action
  reconcile, not retryable. The page is served locally to a real browser, so the request
  events are Playwright's own: no account, no Flow request, no credits.

  Scenario: No submit left while composing
    Given a composer page served locally
    When the prompt is composed and the submit step clicks Create
    Then Create was clicked once

  Scenario: A record fetch left while composing
    Given a composer page served locally
    When the page fetches a record while the prompt is composed
    And the submit step clicks Create
    Then Create was clicked once

  Scenario: A stray submit left while composing
    Given a composer page served locally
    When the page sends a submit request while the prompt is composed
    And the submit step clicks Create
    Then Create was not clicked
    And every error envelope reads charged maybe, next action reconcile, not retryable
