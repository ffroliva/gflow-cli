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

  Scenario: A hidden expand toggle ahead of the visible one does not stall the click
    Given a collapsed project page with a hidden expand toggle ahead of the visible one
    When the project is renamed
    Then the rail's expand toggle was clicked once
    And the rename was sent once and Flow's title is returned

  Scenario: A CSS-hidden title input still opens the collapsed rail
    Given a collapsed project page with a CSS-hidden title input
    When the project is renamed
    Then the rail's expand toggle was clicked once
    And the rename was sent once and Flow's title is returned

  Scenario: A persistent CSS-hidden title input does not stall or capture typing after the rail opens
    Given a collapsed project page with a persistent CSS-hidden title input
    When the project is renamed
    Then the rail's expand toggle was clicked once
    And the rename was sent once and Flow's title is returned
    And the hidden title input was not typed into

  Scenario: An open rail whose expand toggle renders before the title input is not clicked
    Given an open project page whose expand toggle renders before the title input
    When the project is renamed
    Then the rail's expand toggle was not clicked
    And the rename was sent once and Flow's title is returned

  Scenario: An expand toggle whose ligature is a mat-icon is found and clicked
    Given a collapsed project page whose expand toggle draws its ligature in a mat-icon
    When the project is renamed
    Then the rail's expand toggle was clicked once
    And the rename was sent once and Flow's title is returned

  Scenario: Two visible expand toggles are not guessed between
    Given a collapsed project page with a second visible expand toggle ahead of the rail's
    When the project is renamed
    Then no expand toggle was clicked and the rename reports selector drift

  Scenario: A second toggle that appears after the toggles are counted is not clicked
    Given a collapsed project page that adds a second visible expand toggle once the toggles are counted
    When the project is renamed
    Then no expand toggle was clicked and the rename reports selector drift
