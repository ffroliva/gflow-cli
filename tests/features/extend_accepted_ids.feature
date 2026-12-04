@e2e @e2e_video
Feature: An accepted extend that fails before it is saved names the extension
  On flow.google.com `gflow video extend` clicks Flow's own extend submit, waits for the
  generation and then reads the clip's bytes. Once Flow has accepted the submit, a failure
  that ends the run may follow a charge, so the error names the accepted media id, reads
  charged "maybe" and next_action "reconcile", and is never retried. The named id is the
  clip Flow made: `gflow data download` saves it without a new submit.

  Scenario: The CLI names the extension when reading its bytes fails after Flow accepted
    Given a finished clip on a profile served flow.google.com
    When "gflow video extend" fails with an untyped error while reading the finished clip
    Then the error names the accepted extension, charged "maybe" and next_action "reconcile"
    And exactly one extend submit was observed
    And "gflow data download" of that media id saves an mp4
