@e2e @e2e_auth
Feature: Renaming a project while Flow's left rail is collapsed (#2145)
  Scenario: The collapsed rail is opened to reach the title input
    Given a project page whose left rail is collapsed
    When the project is renamed
    Then the rail's expand toggle was clicked once
    And the rename was sent once and Flow's title is returned

  Scenario: An open rail is left alone
    Given a project page whose left rail is open
    When the project is renamed
    Then the rail's expand toggle was not clicked
    And the rename was sent once and Flow's title is returned
