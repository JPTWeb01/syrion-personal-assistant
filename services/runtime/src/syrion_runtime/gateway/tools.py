"""Tool registry interface. Deny by default: a tool that is not registered cannot be proposed.

The first real tools, files.read and files.list, live in syrion_runtime.tools.files.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass
from typing import Any

from syrion_runtime.gateway.operation import OperationFields, OperationRequest, RiskTier

ParamValidator = Callable[[OperationFields], None]
Executor = Callable[[OperationRequest], dict[str, Any]]
# Yields what the operation produces as it goes and returns a summary of how it ended.
StreamExecutor = Callable[[OperationRequest], Generator[Any, None, dict[str, Any]]]


def _accept_nothing(_operation: OperationFields) -> None:
    raise ValueError("this tool declares no parameter validator")


def _run_nothing(_operation: OperationRequest) -> dict[str, Any]:
    raise ValueError("this tool declares no executor")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """What a tool declares. The risk tier and reversibility come from here, never from the agent.

    validate raises ValueError when the target or params are not acceptable. It runs before a
    proposal is stored and again on the frozen operation just before execute. execute receives only
    that frozen, approved operation and returns a JSON object; it raises ValueError (with a ``code``
    attribute where it has one) when it refuses.
    """

    name: str
    risk_tier: RiskTier
    reversible: bool
    validate: ParamValidator = _accept_nothing
    execute: Executor = _run_nothing
    # For an operation that produces its result over time (a cloud reply, ADR-0022). Run only by
    # PermissionGateway.execute_stream, after consuming the approval.
    stream: StreamExecutor | None = None
    # Approved only on the PC's own dashboard, never from a paired phone (ADR-0030).
    local_only: bool = False


class ToolRegistry:
    def __init__(self, tools: Iterable[ToolSpec] = ()) -> None:
        self._tools: dict[str, ToolSpec] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"tool {tool.name!r} registered twice")
            self._tools[tool.name] = tool

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)
