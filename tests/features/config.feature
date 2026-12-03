Feature: gflow config
  The configuration command edits the gflow dotenv files without leaking a secret,
  corrupting a file, or getting locked out by a broken value.

  Scenario: A secret passed as an argument is refused
    Given an empty gflow home
    When I run "gflow config set GFLOW_CLI_LLM_API_KEY sk-test-1234567890"
    Then the exit code is 2
    And the output does not contain "sk-test-1234567890"
    And no .env file exists in the gflow home

  Scenario: An invalid value leaves the file byte-identical
    Given the home .env contains "GFLOW_CLI_MAX_CREDITS=5" with CRLF line endings and a comment
    When I run "gflow config set GFLOW_CLI_MAX_CREDITS -- -1"
    Then the exit code is 2
    And the home .env is byte-identical to before

  Scenario: The configuration command repairs a broken file
    Given the current directory .env contains "GFLOW_CLI_MAX_CREDITS=-1"
    And "gflow docs" exits 11
    When I run "gflow config unset GFLOW_CLI_MAX_CREDITS --local"
    Then the exit code is 0
    And "gflow docs" no longer exits 11
