"""Add lease and heartbeat fields to test attempts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_attempt_leases"
down_revision: str | None = "0003_normalize_audit_project_fk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("test_attempts", sa.Column("lease_id", sa.String(length=36), nullable=True))
    op.add_column("test_attempts", sa.Column("leased_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("test_attempts", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_test_attempts_lease_id", "test_attempts", ["lease_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_test_attempts_lease_id", table_name="test_attempts")
    op.drop_column("test_attempts", "heartbeat_at")
    op.drop_column("test_attempts", "leased_at")
    op.drop_column("test_attempts", "lease_id")
