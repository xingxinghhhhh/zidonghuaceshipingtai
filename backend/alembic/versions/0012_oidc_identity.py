"""Add OIDC identity linkage and managed project memberships."""

import sqlalchemy as sa
from alembic import op

revision = "0012_oidc_identity"
down_revision = "0011_env_vars_secrets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.alter_column("password_hash", existing_type=sa.String(length=512), nullable=True)
        batch.add_column(sa.Column("oidc_issuer", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("oidc_subject", sa.String(length=255), nullable=True))
    op.create_index("uq_users_oidc_identity", "users", ["oidc_issuer", "oidc_subject"], unique=True)
    with op.batch_alter_table("project_members") as batch:
        batch.add_column(sa.Column("assignment_source", sa.String(length=20), server_default="local", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("project_members") as batch:
        batch.drop_column("assignment_source")
    op.drop_index("uq_users_oidc_identity", table_name="users")
    with op.batch_alter_table("users") as batch:
        batch.drop_column("oidc_subject")
        batch.drop_column("oidc_issuer")
        batch.alter_column("password_hash", existing_type=sa.String(length=512), nullable=False)
