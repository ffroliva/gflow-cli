@e2e @e2e_auth
Feature: A page closed after the submit click is not a retryable closed browser (#1761)
  Between the submit click and Flow's parsed reply no media id is known yet, but Flow may
  already have accepted the submit. A page that closes in that window must not read as
  `BrowserSessionClosedError` (exit 15), whose class means "recreate the client and
  retry". The composer is a local page in a real browser whose submit button closes the
  page when clicked: no account, no Flow request, no credits.

  Scenario: The page closes on the video submit click
    Given a composer page whose submit button closes the page
    When the driver submits a video
    Then it fails with exit 9, charged maybe, not retryable, next action reconcile
    And submit was clicked once

  Scenario: The page closes on the image submit click
    Given a composer page whose submit button closes the page
    When the driver submits an image
    Then it fails with exit 9, charged maybe, not retryable, next action reconcile
    And submit was clicked once

  Scenario: A page closed before the click stays a retryable closed browser
    Given a composer page that is already closed
    When the driver submits a video
    Then it fails with Playwright's closed-page error
    And submit was never clicked
