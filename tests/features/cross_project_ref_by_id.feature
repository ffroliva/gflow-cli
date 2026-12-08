@e2e @e2e_image
Feature: An image from another project is referenced by its media id
  Flow's media picker is scoped to one project, so the composer cannot select an image that
  lives elsewhere, and gflow refused such a --ref with exit 36. Flow's own image request
  (ogiZ0b) names a reference by media id alone and accepts an id from another project of
  the same account, so one such reference goes over direct HTTP (#933).

  Scenario: i2i --ref <uuid> of an image in another project goes direct
    Given an image generated in a fresh project
    When image i2i runs with that image's uuid as --ref in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying that one media id

  Scenario: the MCP image tool references an image in another project by id
    Given an image generated in a fresh project
    When the MCP image tool runs i2i with that image's uuid in the e2e project
    Then the MCP task completes with one image on disk

  Scenario: a media id Flow does not find ends with reference-not-found
    When image i2i runs with an unknown uuid as --ref in the e2e project
    Then the invocation exits 32 asking to fix the input
