@e2e @e2e_auth
Feature: A refused 1080p export reaches the user as a WAF refusal with its outcome
  Flow refuses an export it scores as unusual activity with HTTP 200 and a
  PUBLIC_ERROR_UNUSUAL_ACTIVITY error frame for p0UkFb. The 1080p export spends no
  credits, so that refusal reads charged "no" and next_action "wait", exit 10.

  Scenario: A 1080p export whose p0UkFb reply is a refusal frame reads not charged, wait
    Given a catalogued clip whose 1080p export Flow has not rendered yet
    When its 1080p export's p0UkFb reply is replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame
    Then gflow raises a WAF rejection with exit code 10
    And the refusal reads charged "no" and next_action "wait"
    And the same export with no interception sends p0UkFb and writes the file
