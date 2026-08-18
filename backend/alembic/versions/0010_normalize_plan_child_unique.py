"""Normalize the plan child uniqueness to the explicit unique index."""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_normalize_plan_child_unique"
down_revision: str | None = "0009_test_plan_batch"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("plan_run_items", recreate="auto") as batch_op:
            batch_op.drop_constraint("plan_run_items_test_run_id_key", type_="unique")
    else:
        op.drop_constraint("plan_run_items_test_run_id_key", "plan_run_items", type_="unique")


def downgrade() -> None:
    op.create_unique_constraint("plan_run_items_test_run_id_key", "plan_run_items", ["test_run_id"])
