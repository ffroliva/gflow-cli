@e2e @e2e_auth
Feature: The image settings pane with the aspect dropdown before the model picker (#1772)
  Some accounts are served an image settings pane whose aspect ratio is a dropdown
  (`button.aspect-ratio-menu-trigger`, with the same `arrow_drop_down` icon as the model
  picker) rendered before the model picker. Its menu holds `[role='menuitemradio']` items
  labelled with the ratio token beside a translated word. The pane is served from a local
  page in a real browser, in the shape the report describes: no account, no credits.

  Scenario: The model picker is not the aspect dropdown
    Given the image settings pane with the aspect dropdown first, showing "9:16"
    When the driver binds the image model "Nano Banana Pro"
    Then the model picker shows "Nano Banana Pro"
    And the aspect dropdown still shows "9:16"

  Scenario: The aspect is chosen from the dropdown by its ratio token
    Given the image settings pane with the aspect dropdown first, showing "9:16"
    When the driver binds the aspect "1:1"
    Then the aspect dropdown shows "1:1"
    And nothing is raised

  Scenario Outline: Additional Flow aspect-dropdown ratios are chosen by their ratio token (#1967)
    Given the image settings pane with the aspect dropdown first, showing "9:16"
    When the driver binds the aspect "<ratio>"
    Then the aspect dropdown shows "<ratio>"
    And nothing is raised

    Examples:
      | ratio |
      | 4:5   |
      | 21:9  |

  Scenario: An aspect the dropdown does not list is refused without clicking an option
    Given the image settings pane with a dropdown that lists only "16:9" and "21:9"
    When the driver binds the aspect "1:1"
    Then it fails with exit 23 naming the offered entries
    And the aspect dropdown still shows "16:9"

  Scenario: A dropdown-only aspect is refused cleanly on a legacy 5-radio pane (#1967)
    Given the legacy 5-radio image settings pane with "9:16" selected
    When the driver binds the aspect "4:5"
    Then it fails with exit 11 naming the requested ratio and the five legacy ratios
    And no legacy radio was clicked
