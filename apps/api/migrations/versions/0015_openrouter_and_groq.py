"""allow OpenRouter and Groq as providers"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = {
    "model_providers": "kind",
    "model_invocations": "provider_kind",
    "embedding_invocations": "provider_kind",
    "evaluation_scores": "provider_kind",
}
_BEFORE = ("mock", "openai", "anthropic", "gemini", "ollama")


def _allow(kinds: tuple[str, ...]) -> None:
    values = ", ".join(f"'{kind}'" for kind in kinds)
    for table, column in _COLUMNS.items():
        name = op.f(f"ck_{table}_{column}")
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"{column} IN ({values})")


def upgrade() -> None:
    _allow((*_BEFORE, "openrouter", "groq"))


def downgrade() -> None:
    _allow(_BEFORE)
