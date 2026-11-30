@e2e @e2e_image
Feature: image i2i with only local reference files runs headless under auto (#1554)
  When local --ref files are the only reason for the UI path (an existing project, no other
  reference, a request that would otherwise go direct), the default auto visibility launches
  the browser headless, on the CLI and the MCP tool. A file the catalog holds as an image of
  that project is attached through Flow's UI; a fresh file is uploaded and generated directly.

  Scenario: the CLI attaches a catalogued image file of the project through a headless UI
    Given an existing project from a direct text-to-image run
    When image i2i runs with that run's image file as --ref in that project
    Then the CLI result reports the "ui" route, headless under auto, with one image

  Scenario: the CLI sends a fresh local file directly from a headless launch
    Given an existing project from a direct text-to-image run
    When image i2i runs with a fresh local --ref file in that project
    Then the CLI result reports the "direct" route, headless under auto, with one image

  Scenario: the MCP image tool attaches a catalogued image file of the project through a headless UI
    Given an existing project from a direct text-to-image run
    When the MCP image tool runs with that run's image file as a reference in that project
    Then the MCP result reports the "ui" route, headless under auto, with one image
