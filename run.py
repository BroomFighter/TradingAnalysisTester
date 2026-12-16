"""One command to start PropDesk: python run.py

It creates a virtual environment if needed, installs pinned dependencies, builds
the frontend once, then starts the app at http://127.0.0.1:8000.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
REQUIRED = ["fastapi", "uvicorn", "pandas", "numpy", "yaml", "sklearn", "pyarrow", "httpx"]


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ensure_dependencies() -> None:
    try:
        import fastapi  # noqa: F401
        import pandas  # noqa: F401
        import sklearn  # noqa: F401
        import pyarrow  # noqa: F401
        import yaml  # noqa: F401
        return
    except ImportError:
        pass
    if not venv_python().exists():
        print("Creating .venv ...")
        venv.EnvBuilder(with_pip=True).create(VENV)
    print("Installing pinned dependencies ...")
    subprocess.check_call([str(venv_python()), "-m", "pip", "install", "-q", "-r",
                           str(ROOT / "requirements.txt")])
    script = ROOT / "run.py"
    print("Starting PropDesk with the project virtual environment ...")
    subprocess.check_call([str(venv_python()), str(script), *sys.argv[1:]], cwd=ROOT)
    sys.exit(0)


def ensure_frontend() -> None:
    dist = ROOT / "frontend" / "dist" / "index.html"
    if dist.exists():
        return
    npm = shutil.which("npm")
    if not npm:
        print("npm not found. The API will start without a built frontend.")
        print("Install Node.js, then run: cd frontend && npm install && npm run build")
        return
    frontend = ROOT / "frontend"
    if not (frontend / "node_modules").exists():
        print("Installing frontend dependencies (first run only) ...")
        subprocess.check_call([npm, "install"], cwd=frontend)
    print("Building frontend ...")
    subprocess.check_call([npm, "run", "build"], cwd=frontend)


def main() -> None:
    os.chdir(ROOT)
    ensure_dependencies()
    ensure_frontend()
    import uvicorn

    print("\nPropDesk is starting at http://127.0.0.1:8000")
    print("Keep this window open. Press Ctrl+C to stop.\n")
    uvicorn.run("backend.app:app", host="127.0.0.1", port=8000, reload=False, log_level="info")


if __name__ == "__main__":
    main()
