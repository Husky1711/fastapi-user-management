"""Audit entries can't be changed or deleted (step 2 review, R1-17).

The only change allowed is the one the foreign keys make: `ON DELETE SET NULL` blanks the
actor or organization when that user or organization is deleted. Deleting entries needs
`SET LOCAL app.audit_retention = 'on'` in the same transaction: for a retention job (and
test clean-up), never the application. Revoking UPDATE/DELETE from the app's database role
is the deployment's job (docs/SECURITY.md).

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = """
CREATE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF current_setting('app.audit_retention', true) = 'on' THEN
            RETURN OLD;
        END IF;
    ELSIF (NEW.id, NEW.action, NEW.target_type, NEW.target_id, NEW.metadata, NEW.ip,
           NEW.request_id, NEW.created_at)
          IS NOT DISTINCT FROM
          (OLD.id, OLD.action, OLD.target_type, OLD.target_id, OLD.metadata, OLD.ip,
           OLD.request_id, OLD.created_at)
      AND (NEW.organization_id IS NOT DISTINCT FROM OLD.organization_id
           OR NEW.organization_id IS NULL)
      AND (NEW.actor_user_id IS NOT DISTINCT FROM OLD.actor_user_id
           OR NEW.actor_user_id IS NULL) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'audit_logs is append-only'
        USING ERRCODE = 'insufficient_privilege';
END
$$
"""


def upgrade() -> None:
    op.execute(FUNCTION)
    op.execute(
        "CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER audit_logs_append_only ON audit_logs")
    op.execute("DROP FUNCTION audit_logs_append_only()")
