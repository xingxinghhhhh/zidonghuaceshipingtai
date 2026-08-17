"""Store object keys and byte sizes for centralized artifact storage."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_artifact_object_metadata"
down_revision: str | None = "0004_attempt_leases"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("artifacts", recreate="auto") as batch_op:
        batch_op.alter_column("storage_key", new_column_name="object_key")
        batch_op.add_column(sa.Column("byte_size", sa.Integer(), nullable=True))
    op.execute("UPDATE artifacts SET byte_size = 0 WHERE byte_size IS NULL")
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        op.alter_column("artifacts", "byte_size", nullable=False)
    else:
        with op.batch_alter_table("artifacts", recreate="always") as batch_op:
            batch_op.alter_column("byte_size", nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("artifacts", recreate="auto") as batch_op:
        batch_op.drop_column("byte_size")
        batch_op.alter_column("object_key", new_column_name="storage_key")
