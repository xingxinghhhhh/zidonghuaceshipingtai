"""Normalize the audit project foreign key after the initial schema fix."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_normalize_audit_project_fk"
down_revision: str | None = "0002_audit_project_fk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


CONSTRAINT_NAME = "fk_audit_events_project_id_projects"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    foreign_keys = sa.inspect(bind).get_foreign_keys("audit_events")
    names = {item.get("name") for item in foreign_keys}
    for name in names - {None, CONSTRAINT_NAME}:
        if isinstance(name, str):
            op.drop_constraint(name, "audit_events", type_="foreignkey")
    if CONSTRAINT_NAME not in names:
        op.create_foreign_key(
            CONSTRAINT_NAME,
            "audit_events",
            "projects",
            ["project_id"],
            ["id"],
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_constraint(CONSTRAINT_NAME, "audit_events", type_="foreignkey")
