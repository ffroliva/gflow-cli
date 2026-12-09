@e2e @e2e_auth
Feature: Flow's late "What's new" changelog does not block the upload chooser
  On flow.google.com, Flow can open its "What's new" changelog dialog after the editor
  gate has finished. The dialog's backdrop takes the click on the toolbar Add media
  button, so an upload timed out before any request was sent (#1933). The page-life
  overlay guard dismisses the dialog through its initial-focus button whenever it covers
  a click, and never through its other button, which opens the changelog list and leaves
  the project.

  @e2e @e2e_auth
  Scenario: the changelog opens after the editor gate, over the Add media button
    Given a real browser whose Flow requests are served locally, spending nothing
    And the changelog dialog opens over the Add media button
    When the composer opens the upload chooser
    Then a file chooser opens
    And the changelog was dismissed through its initial-focus button only

  @e2e @e2e_auth
  Scenario: the measured changelog is injected over a real Flow project
    Given a real Flow project page on the e2e profile, past the editor gate
    And the changelog dialog opens over the Add media button
    When the composer opens the upload chooser
    Then a file chooser opens
    And the changelog was dismissed through its initial-focus button only
