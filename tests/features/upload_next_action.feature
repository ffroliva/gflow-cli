@e2e @e2e_image
Feature: a failed upload on flow.google.com names the action its cause needs (#1914)
  An upload that fails without Flow refusing the file is not the file's fault. When the
  request left the page, or Flow answered 200 with nothing gflow can bind, Flow may already
  hold the file, so the error says to reconcile. When nothing left the page, the error says
  to retry. Every cause is exit 27, and nothing is charged.

  Each fault is provoked on Flow's real editor: the chooser is handed nothing, the reply to a
  sent upload is withheld, or Flow's real reply is altered before the app reads it.

  Scenario Outline: an image upload fault names its next action
    Given the editor of an existing project where <fault>
    When an image upload runs
    Then it fails with exit 27, next_action "<action>" and retryable <retryable>

    Examples:
      | fault                                         | action    | retryable |
      | the file chooser is handed nothing            | retry     | true      |
      | the reply to the sent upload is withheld      | reconcile | false     |
      | Flow's 200 reply carries no media id          | reconcile | false     |
      | Flow's 200 reply names the project id first   | reconcile | false     |

  Scenario Outline: a reconcile error names an upload the project holds
    Given the editor of an existing project where <fault>
    When an image upload runs
    Then the project holds the upload the error names

    Examples:
      | fault                                     |
      | the reply to the sent upload is withheld  |
      | Flow's 200 reply carries no media id      |

  Scenario Outline: a video upload fault names its next action
    Given the editor of an existing project where <fault>
    When a video upload runs
    Then it fails with exit 27, next_action "<action>" and retryable <retryable>

    Examples:
      | fault                                     | action    | retryable |
      | the file chooser is handed nothing        | retry     | true      |
      | the reply to the sent upload is withheld  | reconcile | false     |
      | Flow's 200 reply carries no media id      | reconcile | false     |
