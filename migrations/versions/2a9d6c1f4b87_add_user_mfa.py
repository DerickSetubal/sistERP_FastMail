"""Add user MFA state and authentication versioning."""

from alembic import op
import sqlalchemy as sa


revision = "2a9d6c1f4b87"
down_revision = "997d95801cb4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "usuarios",
        sa.Column(
            "mfa_enabled",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "usuarios", sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True)
    )
    op.add_column(
        "usuarios",
        sa.Column("mfa_recovery_codes_hash", sa.Text(), nullable=True),
    )
    op.add_column(
        "usuarios",
        sa.Column("mfa_enrolled_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "usuarios",
        sa.Column("mfa_last_counter", sa.Integer(), nullable=True),
    )
    op.add_column(
        "usuarios",
        sa.Column(
            "auth_version",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("usuarios", "auth_version")
    op.drop_column("usuarios", "mfa_last_counter")
    op.drop_column("usuarios", "mfa_enrolled_at")
    op.drop_column("usuarios", "mfa_recovery_codes_hash")
    op.drop_column("usuarios", "mfa_secret_encrypted")
    op.drop_column("usuarios", "mfa_enabled")
