@e2e @e2e_image
Feature: The image model is switched in the flow.google.com settings pane (#1773)
  An image-to-image run with two local reference images goes through the composer, and
  the settings pane's model picker must open its menu and bind the requested model. A
  run whose requested model is already bound skips the menu, so the scenario binds
  Nano Banana Pro first and then Nano Banana 2.1, which makes both runs open the menu.
  Needs a project on flow.google.com: GFLOW_CLI_E2E_PROJECT.

  Scenario: Two local references, the model menu opened in both directions
    Given a project on flow.google.com and two local reference images
    When the CLI runs image i2i with model "nano-pro"
    Then the command succeeds and the menu bound "Nano Banana Pro"
    When the CLI runs image i2i with model "nano2.1"
    Then the command succeeds and the menu bound "Nano Banana 2.1"
