@e2e @e2e_auth
Feature: A refused 1080p export reaches the user as a WAF refusal with its outcome
  Flow refuses an export it scores as unusual activity with HTTP 200 and a
  PUBLIC_ERROR_UNUSUAL_ACTIVITY error frame for p0UkFb. The 1080p export spends no
  credits, so that refusal reads charged "no" and next_action "wait", exit 10.

  Scenario: A 1080p export whose p0UkFb reply is a refusal frame reads not charged, wait
    Given a clip whose 1080p export with no interception sends p0UkFb and writes the file
    When another clip's 1080p export has its p0UkFb reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame
    Then gflow raises a WAF rejection with exit code 10
    And the refusal reads charged "no" and next_action "wait"

  Scenario: A 1080p export whose p0UkFb reply starts no render times out, not charged, retry
    Given a clip whose 1080p export with no interception sends p0UkFb and writes the file
    When another clip's 1080p export has its p0UkFb reply replaced with an empty frame
    Then gflow raises a transport timeout
    And the timeout reads charged "no" and next_action "retry"

  Scenario: A stored 1080p export whose as29s reply is a refusal frame reads not charged, wait
    Given a clip Flow has already rendered at 1080p, whose export with no interception sends no p0UkFb and writes the file
    When the same clip's export has its as29s replies replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame once the export starts
    Then gflow raises a WAF rejection with exit code 10 from as29s
    And the refusal reads charged "no" and next_action "wait"
