@e2e @e2e_auth
Feature: The browser transport closes Flow's bonus-credit promo before opening a new project
  Flow's bonus-credit promo renders over the projects page after it settles and returns on
  every load (#1557). Its backdrop takes any click aimed at the "New project" button. The
  migrated composer installs a guard that closes it through its close control (#1641); the
  browser transport's editor entry did not, so its "New project" sweep clicked the backdrop
  and reported a missing CTA (#1866).

  Background:
    Given a real browser whose Flow requests are served locally, spending nothing

  @e2e @e2e_auth
  Scenario: the promo covers the New project button when the transport enters a new project
    Given the Flow gallery shows the bonus-credit promo over the New project button
    When the browser transport enters a new project
    Then the editor opens on a new project
    And the promo was closed through its close control, never its claim button
