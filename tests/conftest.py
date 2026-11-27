import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Never read a developer's .env in tests, and never need AI keys.
os.environ.setdefault("CALLISTO_INTERNAL_KEY", "k" * 40)
for var in ("OPENAI_API_KEY", "DEEPGRAM_API_KEY", "PIPELINE_MODE", "STUB_MEET", "FASTAPI_HOST", "CALLISTO_ENABLE_DOCS"):
    os.environ.pop(var, None)

import pytest  # noqa: E402

from config import get_settings  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_settings():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
