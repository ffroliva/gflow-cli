Feature: gflow mcp run serves a client that stamps the 2026-07-28 envelope after initialize
  Claude Desktop opens the connection with initialize and then sends every request with
  the protocol-version key in _meta. The SDK refuses those on a handshake connection
  (#2218); gflow serves them, because the client already chose the handshake era.

  Scenario: A request carrying the envelope after initialize is served
    Given a gflow MCP stdio server
    When the client sends initialize and then tools/list carrying the protocol-version key
    Then tools/list returns the gflow tools

  Scenario: A tool call carrying the envelope after initialize is served
    Given a gflow MCP stdio server
    When the client sends initialize and then tools/call carrying the protocol-version key
    Then the tool call returns a result

  Scenario: A plain ping before initialize does not change that
    Given a gflow MCP stdio server
    When the client sends ping, then initialize, then tools/list carrying the protocol-version key
    Then tools/list returns the gflow tools

  Scenario: A connection that opens with an enveloped request stays in the 2026-07-28 era
    Given a gflow MCP stdio server
    When the client sends tools/list carrying the protocol-version key first
    Then tools/list returns the gflow tools
    And a later initialize is refused as unsupported
