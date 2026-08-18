"""Align auth uniqueness with SQLAlchemy's unique indexes."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_auth_unique_index_alignment"
down_revision: str | None = "0006_local_auth_rbac"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, constraint in (("users", "users_username_key"), ("sessions", "sessions_token_hash_key")):
        names = {item.get("name") for item in inspector.get_unique_constraints(table)}
        if constraint in names:
            op.drop_constraint(constraint, table, type_="unique")


def downgrade() -> None:
    op.create_unique_constraint("sessions_token_hash_key", "sessions", ["token_hash"])
    op.create_unique_constraint("users_username_key", "users", ["username"])
