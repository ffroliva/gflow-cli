# Catalog aliases (#1195)

| Scenario | Expected behavior |
|---|---|
| Invoke either spelling with the same arguments | Both use the canonical callback and Click parameters. Download and list preserve their JSON output. |
| Run either list group without a subcommand | Click lists its five subcommands and exits with code 2. |
| Inspect an alias with plain or JSON help | Plain help names the canonical command. JSON discovery resolves the requested path and preserves the credit decision. |
| Preview a purge with a missing local file | Both spellings report the same stale row. An actual purge removes its local file record. |
| Count invocations or check MCP support | The canonical path receives the usage count. Each alias has its canonical command's MCP mapping or exemption. |
