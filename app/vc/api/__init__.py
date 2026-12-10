"""REST endpoints. Each module adds its routes to the shared Router."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..server import Router
from . import (captions, chat, clean, color, deps, docs, engine, files, jobs, p5, projects, revision_report, revisions,
               soundvault, stt, styles, system, twins, voice)

if TYPE_CHECKING:
    from ..app import App


def register(router: Router, app: App) -> None:
    for module in (system, deps, projects, files, jobs, engine, voice, stt, styles, captions, chat, clean, revisions,
                   revision_report, color, twins, p5, docs, soundvault):
        module.register(router, app)
