"""Revisão preservada; novos administradores são criados na inicialização."""

revision: str = "b45d72acd203"
down_revision: str | None = "a34c61fbc192"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    raise RuntimeError(
        "A migração do administrador não pode ser revertida automaticamente."
    )
