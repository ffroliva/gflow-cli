@e2e @e2e_image
Feature: Direct Nano Banana 3 requests at classic aspect ratios
  Each example submits one image request. Run the examples separately to respect the
  profile's submission cadence. The references are existing media IDs when submitted.

  Scenario Outline: <adapter> requests <refs> references at <aspect> over direct HTTP
    Given an existing test project with <refs> uploaded reference images
    When the <adapter> generates a Nano Banana 3 image at <aspect>
    Then the direct request carries <refs> reference IDs and saves a <width>x<height> image

    Examples:
      | adapter | refs | aspect | width | height |
      | CLI     | 0    | 16:9   | 2720  | 1530   |
      | MCP     | 0    | 4:3    | 2336  | 1752   |
      | CLI     | 1    | 1:1    | 2048  | 2048   |
      | MCP     | 1    | 16:9   | 2720  | 1530   |
      | CLI     | 2    | 4:3    | 2336  | 1752   |
      | MCP     | 2    | 1:1    | 2048  | 2048   |
