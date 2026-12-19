@e2e @e2e_image
Feature: More image-reference shapes go over direct HTTP on flow.google.com
  Flow's image request (ogiZ0b) names each reference by media id with a chip caption. Three
  shapes that exited 36 or drove the composer are measured and sent direct (#1906): an
  in-project image with no stored caption (sent with the stand-in caption "image"), one
  reference with nano2-lite, nano-pro, or nano3, and several references.

  Scenario: an in-project image with no stored caption goes direct
    Given an image generated in the e2e project whose catalog row has no caption
    When image i2i runs with that image's uuid as --ref in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 1 media ids

  Scenario: nano2-lite references an image from another project
    Given an image generated in a fresh project
    When image i2i runs with that image's uuid as --ref and model nano2-lite in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 1 media ids

  Scenario: nano3 references an image from another project
    Given an image generated in a fresh project
    When image i2i runs with that image's uuid as --ref and model nano3 in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 1 media ids

  Scenario: two references go direct in one request
    Given two images generated in a fresh project
    When image i2i runs with both uuids as --ref in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 2 media ids

  Scenario: the MCP image tool sends a nano-pro reference from another project direct
    Given an image generated in a fresh project
    When the MCP image tool runs i2i with that image's uuid, nano-pro and 9:16 in the e2e project
    Then the MCP task completes with one image on disk

  Scenario: the MCP image tool sends two references direct
    Given two images generated in a fresh project
    When the MCP image tool runs i2i with both uuids and 9:16 in the e2e project
    Then the MCP task completes with one image on disk

  Scenario: nano2-lite references an uncaptioned image of this project
    Given an image generated in the e2e project whose catalog row has no caption
    When image i2i runs with that image's uuid as --ref and model nano2-lite in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 1 media ids

  Scenario: nano3 references an uncaptioned image of this project
    Given an image generated in the e2e project whose catalog row has no caption
    When image i2i runs with that image's uuid as --ref and model nano3 in the e2e project
    Then the invocation succeeds and saves one image
    And the request went direct carrying 1 media ids

  Scenario: the MCP image tool sends an uncaptioned image of this project direct with nano3
    Given an image generated in the e2e project whose catalog row has no caption
    When the MCP image tool runs i2i with that image's uuid, nano3 and 9:16 in the e2e project
    Then the MCP task completes with one image on disk
    And the request went direct carrying 1 media ids
