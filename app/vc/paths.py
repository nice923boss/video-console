"""Filesystem layout of the app and its runtime data folder."""
from __future__ import annotations

import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = APP_DIR.parent
WEB_DIR = APP_DIR / "web"
BUILTIN_WORKFLOWS_DIR = APP_DIR / "workflows"


class Paths:
    """All runtime locations. `home` is this computer's data folder: settings, keys, logs, tools and the running
    copy's own files. `data` holds the projects and what belongs to them; it is the home too, unless `library`
    names a data folder elsewhere, e.g. on an external drive (see datadir.py)."""

    def __init__(self, data_dir: str | Path | None = None, library: str | Path | None = None):
        base = data_dir or os.environ.get("VC_DATA_DIR") or (ROOT_DIR / "data")
        self.home = Path(base).resolve()
        # The library keeps the path it was picked by: resolving would turn a mapped or substituted drive letter
        # into the place behind it, which no longer matches the choice and still exists once the letter is gone.
        self.data = Path(os.path.abspath(library)) if library else self.home
        self.external = self.data != self.home
        # with the projects
        self.projects = self.data / "projects"
        self.trash = self.data / "trash"
        self.tmp = self.data / "tmp"
        self.jobs_file = self.data / "jobs.json"
        self.costs_file = self.data / "costs.json"
        # with this computer
        self.logs = self.home / "logs"
        self.run = self.home / "run"
        self.workflows = self.home / "workflows"
        self.tools = self.home / "tools"  # ffmpeg and Video2X installed from the settings page
        self.settings_file = self.home / "settings.json"
        self.secrets_file = self.home / "secrets.json"
        self.model_catalog_file = self.home / "model-catalog.json"
        self.pid_file = self.run / "server.json"

    def library_folders(self) -> tuple[Path, ...]:
        return self.projects, self.trash, self.tmp

    def ensure(self) -> None:
        for p in (self.home, self.logs, self.run, self.workflows):
            p.mkdir(parents=True, exist_ok=True)
        for p in self.library_folders():
            # A folder elsewhere is never made from nothing: its drive may just have been unplugged.
            p.mkdir(parents=not self.external, exist_ok=True)
