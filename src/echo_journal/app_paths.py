"""Locate the directory holding the application's bundled assets."""

from pathlib import Path


def _looks_like_app_dir(path: Path) -> bool:
    """Return ``True`` when ``path`` appears to contain app assets."""
    return (
        (path / "templates").is_dir()
        and (path / "static").is_dir()
        and (path / "prompts.yaml").is_file()
    )


def discover_app_dir(module_file: str) -> Path:
    """Best-effort discovery of the application root for ``module_file``."""
    module_dir = Path(module_file).resolve().parent
    candidates: list[Path] = [
        module_dir.parent.parent,  # src layout: <repo>/src/echo_journal
        module_dir.parent,  # wheel layout: <venv>/site-packages/echo_journal
        Path.cwd(),  # container runtime: /app
    ]
    for candidate in candidates:
        if _looks_like_app_dir(candidate):
            return candidate
    return module_dir.parent
