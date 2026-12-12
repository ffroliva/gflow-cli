@e2e @e2e_auth
Feature: An image upscale that receives no image, or a refusal, reports its own outcome
  A 2K image upscale spends no credits, so when Flow's reply carries no image and no blob
  arrives before the budget ends, the timeout reads charged "no" and next_action "retry"
  (#1571). A refusal of the request the menu click sends is reported as one (#559). The
  click sends SPrCad or LcEY2c.

  Scenario: A 2K image upscale whose reply carries no image times out, not charged, retry
    Given a catalogued image whose 2K upscale with no interception writes the file
    When the same 2K upscale has its reply replaced with an empty frame
    Then gflow raises a transport timeout after one upscale request
    And the image timeout reads charged "no" and next_action "retry"

  Scenario: A refused 2K image upscale is reported as a refusal, not as a timeout
    Given a catalogued image
    When its 2K upscale request is answered with Flow's refusal
    Then gflow raises a refusal naming the unusual activity reason
    And the refusal reads charged "no"
