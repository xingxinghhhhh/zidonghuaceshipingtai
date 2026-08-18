"""Add structured environment variables and encrypted secret metadata."""

from __future__ import annotations

import json
import re

import sqlalchemy as sa
from alembic import op

revision: str = "0011_env_vars_secrets"
down_revision: str | None = "0010_normalize_plan_child_unique"
branch_labels: str | None = None
depends_on: str | None = None

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,99}$")


def upgrade() -> None:
    op.create_table(
        "environment_variables",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("environment_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("value_type", sa.String(length=20), nullable=False, server_default="plain"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"]),
        sa.UniqueConstraint("environment_id", "name", name="uq_environment_variable"),
    )
    op.create_index("ix_environment_variables_environment_id", "environment_variables", ["environment_id"], unique=False)
    op.create_table(
        "environment_secrets",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("environment_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("nonce", sa.String(length=64), nullable=False),
        sa.Column("key_version", sa.String(length=40), nullable=False, server_default="local-v1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"]),
        sa.UniqueConstraint("environment_id", "name", name="uq_environment_secret"),
    )
    op.create_index("ix_environment_secrets_environment_id", "environment_secrets", ["environment_id"], unique=False)

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, variables_json FROM environments")).mappings().all()
    for row in rows:
        try:
            values = json.loads(row["variables_json"] or "{}")
        except (TypeError, ValueError):
            values = {}
        if not isinstance(values, dict):
            continue
        for name, value in values.items():
            if not isinstance(name, str) or not isinstance(value, str) or not NAME_RE.fullmatch(name):
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO environment_variables "
                    "(id, environment_id, name, value, value_type, created_at, updated_at) "
                    "VALUES (:id, :environment_id, :name, :value, 'plain', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
                ),
                {"id": _new_id(), "environment_id": row["id"], "name": name, "value": value},
            )


def _new_id() -> str:
    from uuid import uuid4

    return str(uuid4())


def downgrade() -> None:
    op.drop_index("ix_environment_secrets_environment_id", table_name="environment_secrets")
    op.drop_table("environment_secrets")
    op.drop_index("ix_environment_variables_environment_id", table_name="environment_variables")
    op.drop_table("environment_variables")
