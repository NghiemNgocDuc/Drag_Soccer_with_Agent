"""Content versions for local assets, with bounded hashing work per process."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import re
from pathlib import Path


@lru_cache(maxsize=1024)
def _digest(path: str, modified_ns: int, size: int) -> str:
    # The stat fields are cache keys: a changed file is rehashed in development,
    # while ordinary requests never reread the asset contents.
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def asset_version(static_folder: str, filename: str) -> str | None:
    """Return a content version only for an existing file inside static_folder."""
    try:
        root = Path(static_folder).resolve()
        path = (root / filename).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return None
        info = path.stat()
        return _digest(str(path), info.st_mtime_ns, info.st_size)
    except (OSError, ValueError):
        return None


def install_static_versions(app) -> None:
    @app.url_defaults
    def add_static_version(endpoint, values):
        if endpoint == "static" and "filename" in values and "v" not in values:
            version = asset_version(app.static_folder, values["filename"])
            if version:
                values["v"] = version

    @app.after_request
    def static_cache_policy(response):
        from flask import request

        if request.endpoint != "static":
            return response
        # Bare URLs remain supported (CSS/ES-module relative imports included).
        # They revalidate via Flask's ETag so a deployment cannot strand clients
        # on old code. Never cache error responses or mismatched old versions.
        if response.status_code not in (200, 304):
            response.headers["Cache-Control"] = "no-store"
        else:
            filename = (request.view_args or {}).get("filename", "")
            version = request.args.get("v")
            font_hash = re.search(r"\.([0-9a-f]{16})\.woff2$", filename)
            if not version and font_hash:
                version = font_hash[1]
            if version and version == asset_version(app.static_folder, filename):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "public, max-age=0, must-revalidate"
        return response
