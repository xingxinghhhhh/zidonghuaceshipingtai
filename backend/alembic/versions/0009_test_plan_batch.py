"""Add immutable test plan versions and serial plan runs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_test_plan_batch"
down_revision: str | None = "0008_ci_tokens_and_run_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "test_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_test_plans_project_id", "test_plans", ["project_id"], unique=False)

    op.create_table(
        "test_plan_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("test_plan_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["test_plan_id"], ["test_plans.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("test_plan_id", "version", name="uq_test_plan_version"),
    )
    op.create_index("ix_test_plan_versions_test_plan_id", "test_plan_versions", ["test_plan_id"], unique=False)
    op.create_index("ix_test_plan_versions_status", "test_plan_versions", ["status"], unique=False)

    op.create_table(
        "plan_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("plan_version_id", sa.String(length=36), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("test_case_version_id", sa.String(length=36), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["plan_version_id"], ["test_plan_versions.id"]),
        sa.ForeignKeyConstraint(["test_case_version_id"], ["test_case_versions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_version_id", "ordinal", name="uq_plan_item_ordinal"),
    )
    op.create_index("ix_plan_items_plan_version_id", "plan_items", ["plan_version_id"], unique=False)
    op.create_index("ix_plan_items_test_case_version_id", "plan_items", ["test_case_version_id"], unique=False)

    op.create_table(
        "plan_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("plan_version_id", sa.String(length=36), nullable=False),
        sa.Column("environment_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("requested_by", sa.String(length=120), nullable=False),
        sa.Column("requested_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("executor_kind", sa.String(length=40), nullable=False),
        sa.Column("source", sa.String(length=200), nullable=True),
        sa.Column("ref", sa.String(length=200), nullable=True),
        sa.Column("commit", sa.String(length=120), nullable=True),
        sa.Column("lease_id", sa.String(length=36), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["plan_version_id"], ["test_plan_versions.id"]),
        sa.ForeignKeyConstraint(["environment_id"], ["environments.id"]),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "idempotency_key", name="uq_plan_run_idempotency"),
    )
    op.create_index("ix_plan_runs_project_id", "plan_runs", ["project_id"], unique=False)
    op.create_index("ix_plan_runs_plan_version_id", "plan_runs", ["plan_version_id"], unique=False)
    op.create_index("ix_plan_runs_status", "plan_runs", ["status"], unique=False)
    op.create_index("ix_plan_runs_lease_id", "plan_runs", ["lease_id"], unique=False)
    op.create_index("ix_plan_runs_requested_by_user_id", "plan_runs", ["requested_by_user_id"], unique=False)

    op.create_table(
        "plan_run_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("plan_run_id", sa.String(length=36), nullable=False),
        sa.Column("plan_item_id", sa.String(length=36), nullable=False),
        sa.Column("test_run_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["plan_run_id"], ["plan_runs.id"]),
        sa.ForeignKeyConstraint(["plan_item_id"], ["plan_items.id"]),
        sa.ForeignKeyConstraint(["test_run_id"], ["test_runs.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_run_id", "plan_item_id", name="uq_plan_run_item"),
        sa.UniqueConstraint("test_run_id", name="plan_run_items_test_run_id_key"),
    )
    op.create_index("ix_plan_run_items_plan_run_id", "plan_run_items", ["plan_run_id"], unique=False)
    op.create_index("ix_plan_run_items_plan_item_id", "plan_run_items", ["plan_item_id"], unique=False)
    op.create_index("ix_plan_run_items_test_run_id", "plan_run_items", ["test_run_id"], unique=True)
    op.create_index("ix_plan_run_items_status", "plan_run_items", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_plan_run_items_status", table_name="plan_run_items")
    op.drop_index("ix_plan_run_items_test_run_id", table_name="plan_run_items")
    op.drop_index("ix_plan_run_items_plan_item_id", table_name="plan_run_items")
    op.drop_index("ix_plan_run_items_plan_run_id", table_name="plan_run_items")
    op.drop_table("plan_run_items")
    op.drop_index("ix_plan_runs_status", table_name="plan_runs")
    op.drop_index("ix_plan_runs_lease_id", table_name="plan_runs")
    op.drop_index("ix_plan_runs_requested_by_user_id", table_name="plan_runs")
    op.drop_index("ix_plan_runs_plan_version_id", table_name="plan_runs")
    op.drop_index("ix_plan_runs_project_id", table_name="plan_runs")
    op.drop_table("plan_runs")
    op.drop_index("ix_plan_items_test_case_version_id", table_name="plan_items")
    op.drop_index("ix_plan_items_plan_version_id", table_name="plan_items")
    op.drop_table("plan_items")
    op.drop_index("ix_test_plan_versions_status", table_name="test_plan_versions")
    op.drop_index("ix_test_plan_versions_test_plan_id", table_name="test_plan_versions")
    op.drop_table("test_plan_versions")
    op.drop_index("ix_test_plans_project_id", table_name="test_plans")
    op.drop_table("test_plans")
