import os
from pathlib import Path

from app.settings import load_project_env


def test_project_env_preserves_environment_values_and_loads_missing_values(
    tmp_path: Path,
    monkeypatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLM_API_KEY=from-file\nLLM_MODEL=from-file-model\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("TWIGGY_DISABLE_DOTENV", raising=False)
    monkeypatch.setenv("LLM_API_KEY", "from-environment")
    monkeypatch.delenv("LLM_MODEL", raising=False)

    load_project_env(env_file)

    assert os.environ["LLM_API_KEY"] == "from-environment"
    assert os.environ["LLM_MODEL"] == "from-file-model"


def test_project_env_can_be_disabled_for_tests(tmp_path: Path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_API_KEY=must-not-load\n", encoding="utf-8")
    monkeypatch.setenv("TWIGGY_DISABLE_DOTENV", "1")
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    load_project_env(env_file)

    assert "LLM_API_KEY" not in os.environ
