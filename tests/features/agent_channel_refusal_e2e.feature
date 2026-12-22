@e2e @e2e_auth
Feature: A refusal on the agent channel's stream is typed like the classic layout's (#2226)
  Flow's agent-centric composer states a reCAPTCHA refusal as one WebChannel frame on
  flowCreationAgent/streamCreationAgentChat. The page aborts that request once it has the chunk,
  so the recorded body is empty. The reply wait reads the chunk from the browser as it arrives
  and ends as the classic layout's refusal: not retryable, to be checked against the project and waited out, never re-run at once.

  Scenario: A refusal frame the page aborts on ends the wait as the WAF refusal
    Given a composer page whose submit streams the reported refusal frame and aborts on it
    When the run waits for a reply with a 30 second budget
    Then the wait ends within 10 seconds
    And the run is reported as a WAF rejection, exit 10, to reconcile, never retryable

  Scenario: A stream that states no refusal leaves the wait running
    Given a composer page whose submit streams a chunk with no stated reason
    When the run waits for a reply with a 3 second budget
    Then the wait sits out its budget
