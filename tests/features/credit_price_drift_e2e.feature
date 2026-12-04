@e2e @e2e_auth
Feature: gflow doctor tracks Flow's credit prices in the model catalog (#1555)
  Each usage entry of Flow's model catalog (HTrJv) carries its credit cost per tier, and that
  cost times the output count is the quote Flow shows before submit. gflow records the costs of
  the settings it measured and reports, as information, any that Flow changes.

  Scenario: the live catalog's credit costs are read and compared with gflow's recorded ones
    Given a signed-in profile with the direct read on
    When Flow's model catalog is read the way gflow doctor reads it
    Then every tracked usage key on at least two models carries a readable cost per tier
    And gflow doctor names exactly the tracked costs that differ, as information
