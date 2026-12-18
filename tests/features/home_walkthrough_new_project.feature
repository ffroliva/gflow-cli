@e2e @e2e_auth
Feature: A project is created while Flow's home walkthrough is pending
  flow.google.com opens a walkthrough a few seconds after its home loads until it has been
  ended. It switches the home to the quick-flows tab, which renders no New project button, and
  its click shield takes the click on the Projects tab, so project create failed with exit 23.

  Scenario: project create while the walkthrough is up
    Given a profile on which Flow's home walkthrough is open and has never been ended
    When the user runs "gflow project create"
    Then the command succeeds and returns the new project's id
