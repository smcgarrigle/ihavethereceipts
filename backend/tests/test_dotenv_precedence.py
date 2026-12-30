"""An exported DATABASE_URL must win over any .env file the app finds.

app/main.py calls load_dotenv() without a path, which searches upward from
app/ for a .env. From a git worktree under .claude/worktrees/, that search
reaches the main checkout's .env and its live DATABASE_URL. With
override=True that value replaced the temp database that
scripts/build_static_demo.py exports, and the demo seed was written into the
live grocery.db.

The import runs in a subprocess without TESTING (TESTING skips .env loading
entirely, which would hide the bug). The upward search is redirected to a
decoy .env in tmp_path, so no real .env is read and nothing is written to the
repo: SECRET_KEY and DATABASE_URL are both set, so config.py has nothing to
generate.
"""

import ast
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent

PROBE = """
import sys
import dotenv.main
dotenv.main.find_dotenv = lambda *a, **k: sys.argv[1]
import app.main  # noqa: F401
from app.database import DATABASE_URL
print(DATABASE_URL)
"""

PROBE_SHADOW = """
import os
import sys
import dotenv.main
dotenv.main.find_dotenv = lambda *a, **k: sys.argv[1]
import app.main  # noqa: F401
print(os.getenv("OCR_BACKEND", ""))
"""


def test_exported_database_url_beats_found_dotenv(tmp_path):
    exported = f"sqlite:///{tmp_path / 'exported.db'}"
    decoy = tmp_path / ".env"
    decoy.write_text(f"DATABASE_URL=sqlite:///{tmp_path / 'from-dotenv.db'}\n")

    env = {k: v for k, v in os.environ.items() if k != "TESTING"}
    env.update(
        DATABASE_URL=exported,
        SECRET_KEY="dotenv-precedence-test",
        OCR_BACKEND="local",
        FOLDER_WATCH="0",
    )
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(decoy)],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    resolved = result.stdout.strip().splitlines()[-1]
    assert resolved == exported, f"app used {resolved}, not the exported {exported}"


def test_app_main_ignores_discovered_backend_dotenv(tmp_path):
    """app.main must load the repo-root .env explicitly, never find_dotenv().

    A bare load_dotenv() searches upward from backend/ and picks up a stale
    deprecated backend/.env before config.py loads the root .env, silently
    shadowing OCR_BACKEND=gemini written by start_server.sh.
    """
    stale_backend_env = tmp_path / ".env"
    stale_backend_env.write_text("OCR_BACKEND=stale_from_backend_env\n")

    env = {k: v for k, v in os.environ.items() if k not in {"TESTING", "OCR_BACKEND"}}
    env.update(
        DATABASE_URL=f"sqlite:///{tmp_path / 'shadow.db'}",
        SECRET_KEY="dotenv-shadow-test",
        FOLDER_WATCH="0",
    )
    result = subprocess.run(
        [sys.executable, "-c", PROBE_SHADOW, str(stale_backend_env)],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    resolved = result.stdout.strip().splitlines()[-1]
    assert resolved != "stale_from_backend_env", (
        "app.main called find_dotenv() and loaded a shadowed .env instead of repo-root .env"
    )


def test_no_bare_load_dotenv_or_backend_env_in_app():
    """Every load_dotenv() in backend/app/ must pass an explicit dotenv_path."""
    bare_calls: list[str] = []
    for path in sorted((BACKEND_DIR / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if name != "load_dotenv":
                continue
            has_path = bool(node.args) or any(kw.arg == "dotenv_path" for kw in node.keywords)
            if not has_path:
                rel = path.relative_to(BACKEND_DIR)
                bare_calls.append(f"{rel}:{node.lineno}")
    assert not bare_calls, "bare load_dotenv() calls can load backend/.env:\n  " + "\n  ".join(
        bare_calls
    )


def test_category_tagger_points_at_root_dotenv():
    """category_tagger.env_path must resolve to repo-root .env, not backend/.env."""
    from app.services import category_tagger

    assert category_tagger.env_path.resolve() == (REPO_ROOT / ".env").resolve()
