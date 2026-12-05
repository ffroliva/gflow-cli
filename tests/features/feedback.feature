Feature: gflow feedback
  The feedback command drafts a GitHub issue from the newest local incident bundle.
  It renders allow-listed metadata only, sends nothing, and never files the issue.

  Scenario: Secrets seeded into a failure never reach the feedback draft
    Given an incident captured from a failure whose text holds secrets, after "video t2v <secret> --project <project> --json"
    When I run "gflow feedback"
    Then the exit code is 0
    And the draft holds none of the seeded secrets
    And the draft lists the version, OS, Python, command, flags, exit code, problem type and host
    And the output ends with an issues/new URL

  Scenario: The JSON draft holds no seeded secret either
    Given an incident captured from a failure whose text holds secrets, after "video t2v <secret> --project <project> --json"
    When I run "gflow feedback --json"
    Then the exit code is 0
    And the JSON document has a title, a body and a url
    And the draft holds none of the seeded secrets

  Scenario: Feedback sends nothing by default
    Given an incident captured from a failure whose text holds secrets, after "video t2v --json"
    And network connections, subprocesses and the web browser are forbidden
    When I run "gflow feedback"
    Then the exit code is 0

  Scenario: A tampered manifest renders only allow-listed fields
    Given the newest manifest has an extra key "prompt" and the command "t2v --prompt tampered-secret"
    When I run "gflow feedback --json"
    Then the exit code is 0
    And the output does not contain "tampered-secret"
    And the JSON body names the command "unknown"

  Scenario Outline: An unsafe incident id is refused before any read
    Given the filesystem must not be read
    When I run "gflow feedback <id>"
    Then the exit code is 2

    Examples:
      | id         |
      | ../../.ssh |
      | a/b        |
      | a\b        |

  Scenario: No incident to report
    Given an empty gflow home
    When I run "gflow feedback"
    Then the exit code is 11
    And the output contains "GFLOW_CLI_INCIDENT_CAPTURE"

  Scenario: A linked incidents folder is not followed
    Given the incidents folder is a link to another folder holding a bundle
    When I run "gflow feedback"
    Then the exit code is 11
    And the output contains "link"

  Scenario: The MCP twin returns the draft only
    Given an incident captured from a failure whose text holds secrets, after "video t2v --json"
    When an agent calls gflow_feedback with no arguments
    Then it receives exactly title, body, url and url_truncated besides the status
    And the draft holds none of the seeded secrets
    And the tool has no parameter that files an issue

  Scenario: The MCP twin refuses an unsafe incident id
    Given an empty gflow home
    When an agent calls gflow_feedback with the incident id "../../.ssh"
    Then the tool returns a bad-parameter error
