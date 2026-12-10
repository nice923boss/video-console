"""SoundVault in the edit view's media bin: search the library and play a sound before it goes on the timeline.
Copying one into the project is in files.py (POST /api/projects/{pid}/soundvault), beside the other imports."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .. import soundvault
from ..server import FileResponse, Request, Router

if TYPE_CHECKING:
    from ..app import App


def register(router: Router, app: App) -> None:
    @router.route("GET", "/api/soundvault/health")
    def health(req: Request) -> dict:
        return soundvault.health()

    @router.route("GET", "/api/soundvault/assets")
    def search(req: Request) -> dict:
        return soundvault.search(req.query)

    @router.route("GET", "/api/soundvault/assets/{id}/file")
    def play(req: Request) -> FileResponse:
        item = soundvault.asset(req.params["id"])
        return FileResponse(soundvault.audio_path(item, req.query.get("variant")), cache="no-store")
