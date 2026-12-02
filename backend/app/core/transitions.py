"""Guarded state transitions (GAP-DATA-07).

Each entity declares its allowed `from -> to` moves in a `StateMachine`. Status
changes go through `transition()`, a single conditional UPDATE:

    UPDATE … SET status = :to WHERE id = :id AND status IN (:from_states)

so two concurrent attempts produce one change, and re-running a task is a no-op
instead of a double effect.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Iterable, Mapping
from typing import Any, Generic, TypeVar

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

S = TypeVar("S", bound=enum.Enum)


class InvalidTransition(Exception):  # noqa: N818 - domain name used across the codebase
    """The requested move is not allowed by the entity's state machine."""


class StateMachine(Generic[S]):
    """The allowed status moves of one entity."""

    def __init__(self, name: str, transitions: Mapping[S, Iterable[S]]) -> None:
        self.name = name
        self._edges: dict[S, frozenset[S]] = {
            source: frozenset(targets) for source, targets in transitions.items()
        }

    def allowed(self, source: S, target: S) -> bool:
        """Whether `source -> target` is declared."""
        return target in self._edges.get(source, frozenset())

    def sources(self, target: S) -> frozenset[S]:
        """Every status that may move to `target`."""
        return frozenset(source for source, targets in self._edges.items() if target in targets)

    def check(self, sources: Iterable[S], target: S) -> frozenset[S]:
        """Return `sources` if every `source -> target` is declared, else raise InvalidTransition."""
        requested = frozenset(sources)
        if not requested:
            raise InvalidTransition(f"{self.name}: nothing may move to {target.value}")
        illegal = sorted(source.value for source in requested if not self.allowed(source, target))
        if illegal:
            raise InvalidTransition(
                f"{self.name}: {', '.join(illegal)} -> {target.value} is not allowed"
            )
        return requested


async def transition(
    session: AsyncSession,
    model: Any,
    entity_id: uuid.UUID,
    target: S,
    *,
    machine: StateMachine[S],
    from_states: Iterable[S] | None = None,
    column: str = "status",
    values: Mapping[str, Any] | None = None,
) -> bool:
    """Move one row to `target` if it is currently in an allowed source state.

    `from_states` narrows the sources (default: every source the machine allows).
    `values` sets other columns in the same UPDATE (for example a timestamp).
    Returns True if the row changed, False if it was in another state (or missing).
    Raises InvalidTransition if a requested source can't move to `target`.
    """
    sources = machine.check(machine.sources(target) if from_states is None else from_states, target)
    status_column = getattr(model, column)
    statement = (
        update(model)
        .where(model.id == entity_id, status_column.in_(sources))
        .values({column: target, **(values or {})})
        .execution_options(synchronize_session=False)
    )
    result = await session.execute(statement)
    return bool(result.rowcount == 1)  # type: ignore[attr-defined]
