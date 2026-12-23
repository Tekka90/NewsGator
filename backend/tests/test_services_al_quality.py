"""Quality-gate regression tests for services a-l (guards, logged resilience paths)."""

import pytest

from app.models import Article
from app.services import cluster


def test_require_summary_guard() -> None:
    with pytest.raises(ValueError, match="no summary"):
        cluster._require_summary(Article(id=7, summary=None))
    assert cluster._require_summary(Article(id=7, summary="ok")) == "ok"
