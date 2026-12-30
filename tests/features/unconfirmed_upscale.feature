@e2e @e2e_auth
Feature: An existing clip has a known workflow but no routable aspect in the current listing
  Scenario: Export the clip once through the menu and reuse the held export
    Given a catalogued test clip whose current listing cannot supply the export aspect
    When the CLI requests a new 1080p export
    Then the menu delivers a 1080p video without a direct submission
    And MCP reads the held export without a second menu visit or a credit change
