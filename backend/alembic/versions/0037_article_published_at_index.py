"""Index article.published_at for time-window queries.

The trending-words endpoint scans articles by publish date on every request;
without this index the scan reads the whole table.

Revision ID: 0037_article_published_at_index
Revises: 0036_article_headline
Create Date: 2026-12-22 21:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0037_article_published_at_index"
down_revision: str | None = "0036_article_headline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # if_not_exists: legacy DBs built via create_all already carry model-declared indexes
    op.create_index("ix_article_published_at", "article", ["published_at"], if_not_exists=True)


def downgrade() -> None:
    op.drop_index("ix_article_published_at", table_name="article", if_exists=True)
