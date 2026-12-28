"""S-08, the bypass half: nothing reaches a tool except through the gateway (SECURITY §3, §15).

A tool's executor is held only by the ToolRegistry inside PermissionGateway, and only
PermissionGateway.execute (or execute_stream, for cloud.chat) calls it, after consuming an approval.
The agents so far are the chat (ADR-0022), the notes agent (ADR-0029), the jobs agent (ADR-0031)
and the career agent (ADR-0041): only chat/cloud.py, notes_agent.py, jobs_agent.py and
career_agent.py may propose, run or cancel their own
operations, and none of them can approve them. These
tests read the runtime's source, so a new caller fails here before it ships. The half about a
subagent using its parent's approval is in test_security.py; Phase 7 repeats S-08 for every agent.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

import syrion_runtime

SOURCE = Path(syrion_runtime.__file__).resolve().parent
GATEWAY = SOURCE / "gateway"

# What the HTTP API may ask of the gateway: listing, and the owner's approve or deny. Never
# propose, consume, execute or mark an outcome.
API_MAY_CALL = {"list_pending", "get", "bundle_challenge", "approve", "approve_bundle", "deny"}
# The gateway methods that lead to a tool running, or that record that it ran.
RUNS_A_TOOL = {"propose", "consume", "execute", "execute_stream", "mark_executed", "mark_failed"}
# Agents, by module, and what each may ask of the gateway. The owner's approval stays in the API.
AGENTS = {
    "chat/cloud.py": {"propose", "execute_stream", "cancel"},
    "notes_agent.py": {"propose", "execute", "cancel"},
    "jobs_agent.py": {"propose", "execute", "cancel"},
    "career_agent.py": {"propose", "execute", "cancel"},
    "developer_agent.py": {"propose", "execute", "cancel"},
    "productivity_agent.py": {"propose", "execute", "cancel"},
    "research_agent.py": {"propose", "execute", "cancel"},
    "insights_agent.py": {"propose", "execute", "cancel"},
    "learning_agent.py": {"propose", "execute", "cancel"},
    # The Calendar agent (ADR-0067) also withdraws its own cards and expires overdue ones.
    "calendar_agent/service.py": {"propose", "execute", "cancel", "get", "expire_stale"},
}


def _modules() -> Iterator[tuple[Path, ast.Module]]:
    for path in sorted(SOURCE.rglob("*.py")):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _calls(tree: ast.AST) -> Iterator[ast.Call]:
    yield from (node for node in ast.walk(tree) if isinstance(node, ast.Call))


def _name(node: ast.expr) -> str:
    """The last name of a call's receiver or function: `a.b.gateway` gives `gateway`."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _where(path: Path, node: ast.AST) -> str:
    return f"{path.relative_to(SOURCE).as_posix()}:{getattr(node, 'lineno', '?')}"


def test_the_source_tree_is_found() -> None:
    assert (GATEWAY / "service.py").is_file()
    assert sum(1 for _ in _modules()) > 20


def test_only_the_gateway_calls_a_tool_executor() -> None:
    callers = [
        _where(path, call)
        for path, tree in _modules()
        for call in _calls(tree)
        if isinstance(call.func, ast.Attribute)
        and call.func.attr in {"execute", "validate", "stream"}
        and _name(call.func.value) in {"tool", "spec", "executor"}
    ]
    assert callers, "the gateway no longer calls tool.execute: update this test"
    assert all(caller.startswith("gateway/service.py:") for caller in callers), callers


def test_the_registry_is_built_only_for_the_gateway() -> None:
    built = [
        (path, call)
        for path, tree in _modules()
        for call in _calls(tree)
        if _name(call.func) in {"ToolRegistry", "file_tools", "cloud_tools"}
        # the gateway's own default is an empty registry, which can run nothing
        and not (path == GATEWAY / "service.py" and not call.args and not call.keywords)
    ]
    places = sorted({_where(path, call).split(":")[0] for path, call in built})
    assert places == ["api/app.py"], places
    # ... and there, only as the registry argument of PermissionGateway(...)
    app = SOURCE / "api" / "app.py"
    tree = ast.parse(app.read_text(encoding="utf-8"))
    gateways = [call for call in _calls(tree) if _name(call.func) == "PermissionGateway"]
    assert len(gateways) == 1
    registry = next(k.value for k in gateways[0].keywords if k.arg == "registry")
    inside = {(n.lineno, n.col_offset) for n in ast.walk(registry) if isinstance(n, ast.Call)}
    assert all((call.lineno, call.col_offset) in inside for path, call in built if path == app)


def test_nothing_outside_the_gateway_proposes_consumes_or_executes() -> None:
    callers = [
        f"{_where(path, call)} {_name(call.func.value)}.{call.func.attr}"
        for path, tree in _modules()
        if not path.is_relative_to(GATEWAY)
        for call in _calls(tree)
        if isinstance(call.func, ast.Attribute)
        and call.func.attr in RUNS_A_TOOL
        and "gateway" in _name(call.func.value).lower()
        and call.func.attr not in AGENTS.get(path.relative_to(SOURCE).as_posix(), set())
    ]
    assert callers == []


@pytest.mark.parametrize("agent", sorted(AGENTS))
def test_an_agent_asks_only_for_what_it_is_allowed(agent: str) -> None:
    tree = ast.parse((SOURCE / agent).read_text(encoding="utf-8"))
    used = {
        call.func.attr
        for call in _calls(tree)
        if isinstance(call.func, ast.Attribute) and "gateway" in _name(call.func.value).lower()
    }
    assert used, f"{agent} no longer uses the gateway: update AGENTS"
    assert used <= AGENTS[agent] | {"get"}, used - AGENTS[agent]


@pytest.mark.parametrize("module", sorted((SOURCE / "api").glob("*.py")), ids=lambda p: p.name)
def test_the_api_only_lists_approves_and_denies(module: Path) -> None:
    tree = ast.parse(module.read_text(encoding="utf-8"))
    used = {
        call.func.attr
        for call in _calls(tree)
        if isinstance(call.func, ast.Attribute) and "gateway" in _name(call.func.value).lower()
    }
    assert used <= API_MAY_CALL, used - API_MAY_CALL
