"""Test configuration: isolate storage and the database before app imports."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

TEST_STORAGE = Path(tempfile.mkdtemp(prefix="clipforge-tests-"))
os.environ["STORAGE_ROOT"] = str(TEST_STORAGE)
os.environ["DATABASE_URL"] = f"sqlite:///{(TEST_STORAGE / 'test.db').as_posix()}"
os.environ["CLIPFORGE_ENV"] = "test"
os.environ["WHISPER_DEVICE"] = "cpu"
os.environ["WHISPER_COMPUTE_TYPE"] = "int8"
os.environ["RENDER_FPS"] = "30"
