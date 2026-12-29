@e2e @e2e_auth
Feature: RTL duration sliders and localized Unicode digits

  Scenario: RTL and LTR range sliders bind Arabic-Indic and ASCII durations in Chromium
    Given a headless Chromium page with no network access
    When Flow renders RTL and LTR duration sliders and localized radio labels
    Then keyboard stepping and JS RegExp filters match only the intended durations and counts
