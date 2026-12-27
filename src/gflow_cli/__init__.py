"""gflow-cli — CLI and MCP server for Google Flow."""

import logging as _logging

import structlog as _structlog

__version__ = "0.123.0"

# A deliberate exception to the structlog-only rule: this configures third-party loggers,
# it does not log. httpx logs every request at INFO as "HTTP Request: <METHOD> <full URL>".
# Once anything sets the root
# logger to INFO (constructing the MCP server does), a batchexecute URL's `f.sid` and `bl`
# would reach stderr, which MCP clients persist (#1229 review). Every gflow process imports
# this package first, so the clamp holds in the CLI, the MCP server and the daemon alike.
for _name in ("httpx", "httpcore"):
    _logging.getLogger(_name).setLevel(_logging.WARNING)

# A program that uses gflow as a library may never set structlog up. The default console
# renderer prints the local variables of every frame of a traceback, tokens included.
if not _structlog.is_configured():
    for _processor in _structlog.get_config()["processors"]:
        if isinstance(_processor, _structlog.dev.ConsoleRenderer):
            _processor._exception_formatter = _structlog.dev.plain_traceback  # pyright: ignore[reportPrivateUsage]
