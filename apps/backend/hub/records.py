from typing import Protocol

from .models import Workspace

Cell = str | int | float | bool | None
Row = dict[str, Cell]

RowChange = tuple[str, Row, Row | None]


class WorkspaceRows(Protocol):
    def read_rows(self, workspace: Workspace, names: list[str]) -> dict[str, list[Row]]: ...
    def save_rows(self, workspace: Workspace, changes: list[RowChange], event: Row) -> None: ...
