# Catalog aliases implementation plan

Expose the existing catalog commands under the names requested in #1195.

- [x] Run failing CLI tests for callback identity, options, help and output.
- [x] Register alternate names with independent Click help and canonical telemetry paths.
- [x] Record the CLI paths in JSON discovery, capability coverage and MCP parity tests.
- [x] Document both spellings and regenerate the website and plugin mirrors.
- [x] Exercise the installed CLI against an isolated SQLite catalog.

The list alias mirrors the entire group because Click implements the catalog types as subcommands. Download accepts the Flow media ID already understood by the recovery service.
