import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_project_env(env_file: Path | None = None) -> None:
    if os.getenv("TWIGGY_DISABLE_DOTENV") == "1":
        return
    load_dotenv(
        dotenv_path=env_file or PROJECT_ROOT / ".env",
        override=False,
    )
