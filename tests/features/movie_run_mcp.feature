Feature: Run a movie manifest over MCP with resume and confined inputs (#1459)
  gflow_movie_run runs the multi-scene movie pipeline for an MCP client. A run is keyed
  by its manifest or by a caller-chosen run id, so a repeated call resumes instead of
  billing again; every file it reads or writes stays under the output directory; and a
  run needs an explicit credit cap.

  Scenario: A billed scene whose download failed is fetched on re-run without a new submit
    Given a movie state where scene "s2" is completed with media id "m2" and no local file
    When gflow_movie_run is called with the manifest path
    Then the clip for "m2" is downloaded
    And no generation is submitted
    And the result status is "ok"

  Scenario: An inline manifest without a run id is refused before any submit
    When gflow_movie_run is called with an inline manifest and no run id
    Then the call fails with a fix_input problem
    And no generation is submitted

  Scenario: A manifest path outside the output directory is refused
    When gflow_movie_run is called with manifest path "../movie.toml"
    Then the call fails with a fix_input problem
    And no generation is submitted

  Scenario: Instruction cards are refused on an account served flow.google.com
    Given the account is served flow.google.com
    When gflow_movie_run is called with an inline manifest that has an instruction card
    Then the call fails with a fix_input problem
    And the problem says gflow cannot drive instruction cards on flow.google.com yet
    And no generation is submitted

  Scenario: The same run id twice bills each scene once
    When gflow_movie_run is called with an inline manifest and run id "film-1"
    And gflow_movie_run is called again with the same inline manifest and run id "film-1"
    Then 2 generations were submitted in total
    And the second result status is "ok"

  Scenario: A second call with a running run id is refused
    Given run id "film-1" is held by a running task
    When gflow_movie_run is called with an inline manifest and run id "film-1"
    Then the call fails with a fix_input problem
    And the problem names the running task
    And no generation is submitted

  Scenario: A run with no credit cap is refused
    Given no GFLOW_CLI_MAX_CREDITS is configured
    When gflow_movie_run is called with an inline manifest, run id "film-2" and no max_credits
    Then the call fails with a fix_input problem
    And no generation is submitted

  Scenario: One failed scene makes the run partial and the rest continue
    Given the second scene's generation fails
    When gflow_movie_run is called with an inline manifest and run id "film-3"
    Then the result status is "partial"
    And scene "s1" reports status "ok" with a downloaded clip
    And scene "s2" reports status "failed"

  Scenario: fail_fast stops at the failed scene and reports the rest not started
    Given a three-scene manifest whose second scene's generation fails
    When gflow_movie_run is called with fail_fast true and run id "film-4"
    Then the call fails and reports completed media ids for scene "s1"
    And scene "s3" was never submitted
