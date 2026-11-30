@e2e @e2e_auth
Feature: A refusal on the direct path's status poll or download read ends the run at once
  After Flow accepts a direct 1080p upscale, gflow polls jwpduf for the upscaled record and
  reads the finished clip's URL with as29s. Flow can answer either read with HTTP 200 and a
  PUBLIC_ERROR_UNUSUAL_ACTIVITY error frame.
  The request may already have been accepted, so the refusal reads charged "maybe" and
  next_action "reconcile", exit 10, and nothing is resent.

  Scenario: A direct 1080p upscale whose jwpduf reply is a refusal frame reads maybe, reconcile
    Given a catalogued clip whose direct 1080p upscale with no interception writes a 1080p file
    When the same upscale has its jwpduf reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame
    Then gflow raises a WAF rejection with exit code 10 after one p0UkFb
    And the refusal reads charged "maybe" and next_action "reconcile"

  Scenario: A direct 1080p upscale whose as29s download read is a refusal frame reads maybe, reconcile
    Given a catalogued clip whose direct 1080p upscale with no interception writes a 1080p file
    When the same upscale has its as29s reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame
    Then gflow raises a WAF rejection with exit code 10 after one p0UkFb
    And the refusal reads charged "maybe" and next_action "reconcile"
