"""Persist Topic Radar rule origin.

Revision ID: 0035_topic_rule_source_kind
Revises: 0034_story_set_aside
Create Date: 2026-11-29 08:00:00.000000
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035_topic_rule_source_kind"
down_revision: str | None = "0034_story_set_aside"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("topic_rule") as batch:
        batch.add_column(sa.Column("source_kind", sa.String(8), nullable=True))

    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE topic_rule SET source_kind = 'topic' "
            "WHERE source_topic_id IS NOT NULL"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE topic_rule SET source_kind = 'group' "
            "WHERE source_kind IS NULL AND source_group_id IS NOT NULL"
        )
    )

    # Recover orphaned detected rules from the durable creation event when a
    # reference was lost. Activity is bounded, so remaining until-fade rows are
    # conservatively classified as orphaned rather than user-typed.
    for (detail,) in bind.execute(
        sa.text(
            "SELECT detail "
            "FROM activity_log "
            "WHERE component = 'topics' AND action = 'rule_created'"
        )
    ):
        try:
            payload = json.loads(detail)
        except (TypeError, json.JSONDecodeError):
            continue
        rule_id = payload.get("rule_id")
        if rule_id is None:
            continue
        if payload.get("manual") is True:
            source_kind = "manual"
        elif payload.get("group_id") is not None:
            source_kind = "group"
        elif payload.get("topic_id") is not None:
            source_kind = "topic"
        else:
            continue
        bind.execute(
            sa.text(
                "UPDATE topic_rule SET source_kind = :source_kind "
                "WHERE id = :rule_id AND source_topic_id IS NULL "
                "AND source_group_id IS NULL"
            ),
            {"source_kind": source_kind, "rule_id": rule_id},
        )
    bind.execute(
        sa.text(
            "UPDATE topic_rule SET source_kind = 'orphan' "
            "WHERE source_kind IS NULL AND source_topic_id IS NULL "
            "AND source_group_id IS NULL AND until_fade = 1"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE topic_rule SET source_kind = 'manual' "
            "WHERE source_kind IS NULL"
        )
    )

    with op.batch_alter_table("topic_rule") as batch:
        batch.alter_column(
            "source_kind",
            existing_type=sa.String(8),
            nullable=False,
            server_default="manual",
        )


def downgrade() -> None:
    with op.batch_alter_table("topic_rule") as batch:
        batch.drop_column("source_kind")
