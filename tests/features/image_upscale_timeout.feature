@e2e @e2e_auth
Feature: An image upscale that receives no image reads its scale's outcome
  A 2K image upscale spends no credits, so when Flow's SPrCad reply carries no image and no
  blob arrives before the budget ends, the timeout reads charged "no" and next_action
  "retry" (#1571).

  Scenario: A 2K image upscale whose SPrCad reply carries no image times out, not charged, retry
    Given a catalogued image whose 2K upscale with no interception writes the file
    When the same 2K upscale has its SPrCad reply replaced with an empty frame
    Then gflow raises a transport timeout after one SPrCad
    And the image timeout reads charged "no" and next_action "retry"
