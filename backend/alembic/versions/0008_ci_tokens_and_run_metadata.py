"""Add project CI service tokens and CI run metadata."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_ci_tokens_and_run_metadata"
down_revision: str | None = "0007_auth_unique_index_alignment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ci_service_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("scopes_json", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ci_service_tokens_project_id", "ci_service_tokens", ["project_id"], unique=False)
    op.create_index("ix_ci_service_tokens_token_hash", "ci_service_tokens", ["token_hash"], unique=True)
    op.create_index("ix_ci_service_tokens_expires_at", "ci_service_tokens", ["expires_at"], unique=False)
    op.create_index("ix_ci_service_tokens_created_by_user_id", "ci_service_tokens", ["created_by_user_id"], unique=False)

    with op.batch_alter_table("test_runs", recreate="auto") as batch_op:
        batch_op.add_column(sa.Column("source", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("ref", sa.String(length=200), nullable=True))
        batch_op.add_column(sa.Column("commit", sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("test_runs", recreate="auto") as batch_op:
        batch_op.drop_column("commit")
        batch_op.drop_column("ref")
        batch_op.drop_column("source")
    op.drop_index("ix_ci_service_tokens_created_by_user_id", table_name="ci_service_tokens")
    op.drop_index("ix_ci_service_tokens_expires_at", table_name="ci_service_tokens")
    op.drop_index("ix_ci_service_tokens_token_hash", table_name="ci_service_tokens")
    op.drop_index("ix_ci_service_tokens_project_id", table_name="ci_service_tokens")
    op.drop_table("ci_service_tokens")
