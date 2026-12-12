@e2e @e2e_auth
Feature: An untyped driver error before any submit reads uncharged (#1968)
  A raw Playwright error is not a gflow error, so no class states whether Flow was billed.
  Raised before anything was submitted it must read `charged: no`; after a submit request
  left the page it must keep `maybe`. The page is served locally to a real browser, so the
  errors and the request events are Playwright's own: no account, no Flow request, no
  credits.

  Scenario: A click times out before any submit
    Given a composer page served locally
    When a click times out in a pre-submit region
    Then every error envelope reads charged no, next action none, not retryable

  Scenario: A click times out after a stray submit
    Given a composer page served locally
    When the page sends a submit request and then a click times out in a pre-submit region
    Then every error envelope reads charged maybe, next action none, not retryable

  Scenario: The page is already closed at the image submit gate
    Given a composer page served locally
    And the page is closed
    When the driver submits an image
    Then every error envelope reads charged no, next action none, not retryable
