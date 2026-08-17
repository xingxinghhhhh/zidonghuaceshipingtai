"""Add the project foreign key to audit events."""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_audit_project_fk"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("audit_events") as batch_op:
        batch_op.create_foreign_key(
            "fk_audit_events_project_id_projects",
            "projects",
            ["project_id"],
            ["id"],
        )


def downgrade() -> None:
    with op.batch_alter_table("audit_events") as batch_op:
        batch_op.drop_constraint("fk_audit_events_project_id_projects", type_="foreignkey")
