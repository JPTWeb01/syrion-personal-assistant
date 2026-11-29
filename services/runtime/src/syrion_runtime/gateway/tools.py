"""Tool registry interface. Deny by default: a tool that is not registered cannot be proposed.

Phase 2a registers no tools. files.read and files.list, with their schemas and path policy, arrive
in Phase 2d.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from syrion_runtime.gateway.operation import OperationProposal, RiskTier

ParamValidator = Callable[[OperationProposal], None]


def _accept_nothing(_proposal: OperationProposal) -> None:
    raise ValueError("this tool declares no parameter validator")


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """What a tool declares. The risk tier and reversibility come from here, never from the agent.

    validate raises ValueError when the proposal's target or params are not acceptable. It runs
    before a proposal is stored and, from Phase 2d, again before execution.
    """

    name: str
    risk_tier: RiskTier
    reversible: bool
    validate: ParamValidator = _accept_nothing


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
