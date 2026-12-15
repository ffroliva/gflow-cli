@e2e @e2e_auth
Feature: Raw browser engine navigation failures and timeouts are always typed
  When Chromium navigates to flow.google.com during project creation, project
  rename, or ensure_editor, timeouts, disconnected networks, and known landing
  pages raise typed gflow errors (exit 9, 6, or landing diagnosis) rather than
  leaking raw engine TimeoutError/Error to callers (#1928).

  @e2e @e2e_auth
  Scenario: rename_project and ensure_editor type a real Chromium navigation timeout as exit 9
    Given a headless Chromium browser where flow.google.com navigation stalls past the timeout
    When migrated_composer.rename_project and MigratedComposer.ensure_editor navigate to a project
    Then both raise TransportTimeoutError with charged="no" and exit code 9

  @e2e @e2e_auth
  Scenario: create_project types a real Chromium disconnected network error before Create as exit 6
    Given a headless Chromium browser where flow.google.com navigation aborts with internetdisconnected
    When migrated_composer.create_project opens the projects page
    Then it raises NetworkError with charged="no", retryable=True, and exit code 6

  @e2e @e2e_auth
  Scenario: rename_project landing on /about raises the landing diagnosis even when navigation times out
    Given a headless Chromium browser where navigating to a project redirects to /about and stalls
    When migrated_composer.rename_project navigates to that project
    Then it raises FlowAppError with next_action="reauth" rather than TransportTimeoutError

  @e2e @e2e_auth
  Scenario: a missing remote frame keeps its typed error when screenshot directory creation fails
    Given a Chromium frame picker with no matching name and a file at the screenshot output path
    When the remote frame attachment waits for the missing name in that picker
    Then ReferenceNotFoundError preserves the Chromium timeout without a screenshot path
