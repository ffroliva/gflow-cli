Feature: The prompt history of a generation can be read back (#2237)
  gflow keeps the original prompt, every --tool step and the prompt Flow received,
  and gflow data media shows them.

  Scenario: Two tools in a row keep both texts in order
    Given the tools answer "a cat, filmed" and "a cat, filmed at dusk"
    When an image is generated from "cat" and read back
    Then the original prompt is "cat"
    And the submitted prompt is "a cat, filmed at dusk"
    And the tool steps are "applied: a cat, filmed | applied: a cat, filmed at dusk"

  Scenario: A tool that failed stays on record
    Given the tools answer "a cat, filmed" and nothing
    When an image is generated from "cat" and read back
    Then the submitted prompt is "a cat, filmed"
    And the tool steps are "applied: a cat, filmed | skipped"

  Scenario: Redacted history keeps the outcomes and no text
    Given prompt history is redacted
    And the tools answer "a cat, filmed" and nothing
    When an image is generated from "cat" and read back
    Then no prompt text is readable
    And the tool steps are "applied | skipped"
