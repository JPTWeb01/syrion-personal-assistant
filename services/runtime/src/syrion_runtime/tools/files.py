"""files.read and files.list: the first real tools (SECURITY §4, ADR-0014).

Both are R0: they only read. Each takes a target path and no parameters, so an approval covers
exactly one file or one folder and nothing can widen it. Every check runs when the operation is
proposed and again, on the frozen operation, just before it runs.
"""

from __future__ import annotations

from typing import Any

from syrion_runtime.canonical import sha256_hex
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.tools import fs
from syrion_runtime.tools.paths import FileRefused, PathPolicy

READ_LIMIT = 1024 * 1024  # bytes
LIST_LIMIT = 500  # entries


def _no_params(operation: OperationFields) -> None:
    if operation.params:
        raise FileRefused("invalid_path", "this tool takes no parameters")


def file_tools(policy: PathPolicy) -> list[ToolSpec]:
    def validate_read(operation: OperationFields) -> None:
        _no_params(operation)
        policy.check(operation.target)
        fs.check_file(operation.target)

    def execute_read(operation: OperationRequest) -> dict[str, Any]:
        data = fs.read_file(operation.target, READ_LIMIT)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise FileRefused("not_text", "the file is not UTF-8 text") from None
        return {
            "path": operation.target,
            "bytes": len(data),
            "sha256": sha256_hex(data),
            "text": text,
        }

    def validate_list(operation: OperationFields) -> None:
        _no_params(operation)
        policy.check(operation.target)
        fs.check_directory(operation.target)

    def execute_list(operation: OperationRequest) -> dict[str, Any]:
        folder = operation.target
        found, truncated = fs.list_directory(folder, LIST_LIMIT)
        entries = [
            {"name": entry.name, "kind": entry.kind, "bytes": entry.size}
            for entry in sorted(found, key=lambda e: e.name)
            # A RESTRICTED folder or the runtime's data is left out, not just marked.
            if not policy.hidden(policy.flavour.join(folder, entry.name))
        ]
        return {"path": folder, "entries": entries, "truncated": truncated}

    return [
        ToolSpec(
            "files.read",
            RiskTier.R0,
            reversible=True,
            validate=validate_read,
            execute=execute_read,
        ),
        ToolSpec(
            "files.list",
            RiskTier.R0,
            reversible=True,
            validate=validate_list,
            execute=execute_list,
        ),
    ]
