"""Mac's complete environment must not inherit stale dotenv settings."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("env_file,expected", [(None, "dotenv-default"), ("", "CMAB MDM Portal"), ("custom.env", "dotenv-custom")])
def test_dotenv_source_is_explicit(tmp_path, env_file, expected):
    (tmp_path / ".env").write_text("APP_NAME=dotenv-default\n")
    (tmp_path / "custom.env").write_text("APP_NAME=dotenv-custom\n")
    environment = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "SECRET_KEY": "isolated-config-test-key-32-characters",
        "DATABASE_URL": "postgresql+asyncpg://unused@localhost/cmab_test",
        "DATABASE_URL_SYNC": "postgresql://unused@localhost/cmab_test",
    }
    if env_file is not None:
        environment["MDM_ENV_FILE"] = env_file
    result = subprocess.run(
        [sys.executable, "-c", "from app.core.config import settings; print(settings.APP_NAME)"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == expected
