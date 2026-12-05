@e2e @e2e_video
Feature: An extended clip is downloaded from its own current version
  An extension keeps the source clip's media id and adds a newer version of it, so the
  clip's own route lists more than one version. When Flow's finished reply names no video
  URL, gflow reads the clip from that route and saves the version the run made, not the
  first one listed. While the route still lists only the older version, gflow reloads it
  until the extension is listed, for up to 120 seconds. When Flow lists it later than that,
  the run exits with a billed download failure, and the extension can be recovered later.

  Scenario: The extend run saves the extension when the finished reply names no video URL
    Given a finished clip on a profile served flow.google.com
    When "gflow video extend" runs with Flow's finished reply stripped of its video URL
    Then the run never saves an older version, and the extension can always be recovered
