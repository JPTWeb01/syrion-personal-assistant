"""The allowed folders (roots), managed by the owner at the PC with ``syrion roots``.

A PRIVATE root is a folder file tools may read inside, with approval. A RESTRICTED root is a folder
they may never read, even with an approval (SECURITY S-14); it is usually a folder inside a PRIVATE
one. Each change is written with its audit event in one transaction. The audit event carries the
root id and classification, not the path.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import Engine, insert, select, update
from sqlalchemy.exc import IntegrityError

from syrion_runtime.audit.chain import append_event
from syrion_runtime.storage.models import Root as RootRow
from syrion_runtime.tools import fs
from syrion_runtime.tools.paths import NATIVE, FileRefused, Flavour, RootView, components

OWNER = "owner"


class Classification(StrEnum):
    PRIVATE = "private"
    RESTRICTED = "restricted"


class RootError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Root:
    id: str
    path: str
    classification: Classification
    created_at: int

    @property
    def restricted(self) -> bool:
        return self.classification is Classification.RESTRICTED


def _now() -> datetime:
    return datetime.now(UTC)


class RootStore:
    def __init__(
        self,
        engine: Engine,
        *,
        protected: Sequence[str | os.PathLike[str]] = (),
        clock: Callable[[], datetime] = _now,
        flavour: Flavour = NATIVE,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._flavour = flavour
        # The runtime's own folders, as real paths: never a root, never inside one.
        self.protected = tuple(os.path.realpath(p) for p in protected)

    def active(self) -> list[Root]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(RootRow.id, RootRow.path, RootRow.classification, RootRow.created_at)
                .where(RootRow.removed_at.is_(None))
                .order_by(RootRow.path_key)
            ).all()
        return [Root(r.id, r.path, Classification(r.classification), r.created_at) for r in rows]

    def views(self) -> list[RootView]:
        return [RootView(r.path, r.restricted) for r in self.active()]

    def add(self, path: str | os.PathLike[str], classification: Classification) -> Root:
        try:
            real = fs.real_directory(os.fspath(path))
            _, names = components(real, self._flavour)
        except FileRefused as error:
            raise RootError(error.code, error.detail) from None
        if not names:
            raise RootError("drive_root", "choose a folder, not a whole drive")
        inside = self._flavour.inside
        for protected in self.protected:
            if inside(real, protected) or inside(protected, real):
                raise RootError("runtime_data", "the runtime's own data cannot be a root")
        current = self.active()
        if classification is Classification.PRIVATE and any(
            r.restricted and inside(real, r.path) for r in current
        ):
            raise RootError("inside_restricted", "this folder is inside a RESTRICTED root")

        now = int(self._clock().timestamp())
        root = Root(secrets.token_hex(16), real, classification, now)
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(RootRow).values(
                        id=root.id,
                        path=root.path,
                        path_key=self._flavour.key(root.path),
                        classification=classification.value,
                        created_at=now,
                    )
                )
                append_event(
                    connection,
                    ts=now,
                    type="root.added",
                    actor=OWNER,
                    approval_id=None,
                    operation_hash=None,
                    data={"root_id": root.id, "classification": classification.value},
                )
        except IntegrityError:
            raise RootError("already_added", "this folder is already a root") from None
        return root

    def remove(self, root_id: str) -> Root:
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            row = connection.execute(
                update(RootRow)
                .where(RootRow.id == root_id, RootRow.removed_at.is_(None))
                .values(removed_at=now)
                .returning(RootRow.id, RootRow.path, RootRow.classification, RootRow.created_at)
            ).first()
            if row is None:
                raise RootError("not_found", "no active root with that id")
            append_event(
                connection,
                ts=now,
                type="root.removed",
                actor=OWNER,
                approval_id=None,
                operation_hash=None,
                data={"root_id": row.id, "classification": row.classification},
            )
        return Root(row.id, row.path, Classification(row.classification), row.created_at)
