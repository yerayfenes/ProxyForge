"""Persistent local Magic projects and combined Soriano print jobs."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from .models import ResolvedCard


class Project(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[a-f0-9]{32}$")
    name: str
    kind: Literal['deck', 'custom_tokens'] = 'deck'
    source_url: str = ""
    deck_text: str = ""
    resolved: list[ResolvedCard]
    token_start: int = Field(ge=0)
    token_warnings: list[str] = Field(default_factory=list)
    excluded_tokens: set[int] = Field(default_factory=set)
    common_back: Path

    def active_entries(self) -> list[ResolvedCard]:
        return [r for i, r in enumerate(self.resolved) if i not in self.excluded_tokens]

    def card_count(self) -> int:
        return sum(r.card.quantity for r in self.resolved[:self.token_start])

    def token_count(self) -> int:
        return sum(r.card.quantity for i, r in enumerate(self.resolved)
                   if i >= self.token_start and i not in self.excluded_tokens)


class ProjectStore:
    """JSON snapshots and existing cached artwork survive Docker restarts."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)

    def save(self, project: Project) -> None:
        path = self.folder / (project.id + ".json")
        payload = project.model_dump(mode="json")
        payload["excluded_tokens"] = sorted(project.excluded_tokens)
        data = json.dumps(payload, ensure_ascii=False, indent=2)
        if path.is_file() and path.read_text(encoding="utf-8") == data:
            return
        # Atomic replacement: an interrupted write leaves the previous project intact.
        fd, tmp = tempfile.mkstemp(prefix=".project-", dir=self.folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(data)
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)

    def remove(self, project: Project) -> None:
        """Remove from the active library; keep a recoverable metadata snapshot."""
        source = self.folder / (project.id + ".json")
        archive = self.folder.parent / "deleted-projects"
        archive.mkdir(parents=True, exist_ok=True)
        if not source.is_file():
            raise ValueError("Proyecto no encontrado.")
        os.replace(source, archive / source.name)

    def list(self) -> list[Project]:
        return sorted(
            (Project.model_validate_json(p.read_text(encoding="utf-8"))
             for p in self.folder.glob("*.json")),
            key=lambda p: (p.name.casefold(), p.id),
        )


def combine_projects(projects: list[Project]) -> list[ResolvedCard]:
    """Build a flat print job without losing the originating deck's reverse.

    Preserve order, quantities and explicit/official backs. Only genuinely
    single-faced entries receive their own project's chosen common reverse.
    Never mutate the saved projects or merge card copies across projects.
    """
    combined = []
    for project in projects:
        for item in project.active_entries():
            card = item.card
            if item.front_path is None or not item.front_path.is_file():
                raise ValueError(f"{project.name}: falta el anverso de {card.name}.")
            back = item.back_path
            if card.requires_back or card.back_name:
                if back is None or not back.is_file():
                    raise ValueError(f"{project.name}: falta el reverso propio de {card.name}.")
            elif back is None:
                back = project.common_back
            if back is None or not back.is_file():
                raise ValueError(f"{project.name}: falta el reverso de {card.name}.")
            combined.append(item.model_copy(update={
                "back_path": back,
                "card": card.model_copy(update={"foil": False, "back_foil": False,
                                               "front_only": False}),
            }))
    if not combined:
        raise ValueError("Selecciona al menos un proyecto con cartas.")
    return combined
