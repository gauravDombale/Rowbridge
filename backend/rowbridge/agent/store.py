"""What the agent needs from storage. PostgreSQL provides it in the app, memory in evaluations."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from rowbridge.agent.model import Usage
from rowbridge.core.apply import CleanRow
from rowbridge.core.policy import Answer, Question
from rowbridge.core.profile import FileProfile
from rowbridge.core.recipe import FieldMapping, Recipe
from rowbridge.core.status import ImportStatus
from rowbridge.readers import Table


class ImportGone(Exception):
    """The import was deleted or expired while it was being worked on."""


@dataclass(frozen=True)
class SavedRecipe:
    mappings: list[FieldMapping]
    baseline_errors: dict[str, float]


class ImportStore(Protocol):
    """Storage for one import. Every method can run twice without harm."""

    async def table(self) -> Table: ...

    async def profile(self) -> FileProfile: ...

    async def save_profile(self, profile: FileProfile) -> None: ...

    async def set_status(self, status: ImportStatus) -> None: ...

    async def find_recipe(self) -> SavedRecipe | None: ...

    async def save_mappings(
        self, recipe: Recipe, warnings: Sequence[dict[str, Any]], *, reused: bool
    ) -> None: ...

    async def ask(self, round_number: int, questions: Sequence[Question]) -> list[str]:
        """Saves the questions and makes the import wait. Returns their ids."""
        ...

    async def answers(self) -> dict[str, Answer]:
        """Every answer so far, by question id."""
        ...

    async def finish(
        self, recipe: Recipe, results: Sequence[CleanRow], error_rates: Mapping[str, float]
    ) -> None:
        """Saves the rows and the recipe, and makes the import ready."""
        ...

    async def reserve(self, amount: Decimal) -> bool:
        """Sets money aside, or says that a budget does not allow it."""
        ...

    async def settle(self, reserved: Decimal, spent: Decimal) -> None: ...

    async def record_call(self, purpose: str, usage: Usage, outcome: str) -> None: ...
