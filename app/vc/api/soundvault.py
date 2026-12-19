"""SoundVault in the edit view's media bin: search the library and play a sound before it goes on the timeline.
Copying one into the project is in files.py (POST /api/projects/{pid}/soundvault), beside the other imports.
The library is the one at the setting soundvault.url: this computer's, or another computer's over Tailscale."""
from __future__ import annotations

from typing import TYPE_CHECKING

from .. import soundvault
from ..server import FileResponse, Request, Router
from ..settings import soundvault_url

if TYPE_CHECKING:
    from ..app import App


def register(router: Router, app: App) -> None:
    def base() -> str:
        return app.settings.section("soundvault")["url"]

    @router.route("GET", "/api/soundvault/health")
    def health(req: Request) -> dict:
        return soundvault.health(base())

    @router.route("POST", "/api/soundvault/test")
    def test(req: Request) -> dict:
        """The engines page's connection test, of the typed address before it is saved."""
        return soundvault.health(soundvault_url(req.json_object().get("url")))

    @router.route("GET", "/api/soundvault/assets")
    def search(req: Request) -> dict:
        return soundvault.search(base(), req.query)

    @router.route("GET", "/api/soundvault/assets/{id}/file")
    def play(req: Request) -> FileResponse:
        url = base()
        item = soundvault.asset(url, req.params["id"])
        path = soundvault.audio_path(url, item, req.query.get("variant"), app.paths.tmp / "soundvault")
        return FileResponse(path, cache="no-store")
