"""The ``wait`` schema-description contract (#481), shared by the offline and e2e checks."""

from __future__ import annotations

# Each phrase an agent needs to use wait=false, and why it is there.
REQUIRED_PHRASES: tuple[str, ...] = (
    "task_id",  # what wait=false returns
    "tasks/get",  # status read-back (SEP-2663 Tasks extension)
    "result field",  # the finished job's files ride on tasks/get (#1102)
    "isError",  # a failed generation reads completed (SEP-2663, #1102)
    "tasks/cancel",  # stops the job, not only the row (#1097)
    "pending",  # what the call returns at once
    "tool timeout",  # why an agent would reach for it at all
)

# SEP-2663 removed tasks/result (the server answers it -32601, #1102); #1097 made
# wait=false jobs run, so the old "never generated" warning would be false.
FORBIDDEN_PHRASES: tuple[str, ...] = (
    "tasks/result",
    "never generated",
    "if the client closes the server, it is cancelled",  # An unclaimed recovery stays pending.
)

GENERATION_TOOLS: tuple[str, ...] = ("gflow_generate_image", "gflow_generate_video")


def wait_description_problems(name: str, prop: dict[str, object]) -> list[str]:
    """What is wrong with one tool's ``wait`` schema property; empty when it holds."""
    description = str(prop.get("description", ""))
    problems = [
        f"{name}: wait description lacks {p!r}" for p in REQUIRED_PHRASES if p not in description
    ]
    problems += [
        f"{name}: wait description says {p!r}" for p in FORBIDDEN_PHRASES if p in description
    ]
    if prop.get("default") is not True:
        problems.append(f"{name}: wait default is {prop.get('default')!r}, not true")
    return problems
