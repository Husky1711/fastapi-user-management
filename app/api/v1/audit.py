"""An organization's audit log (`audit:read`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.organizations import LIMITED
from app.core.deps import DbSession, require_permission
from app.core.pagination import Page
from app.schemas.admin import AuditOut, AuditQuery
from app.schemas.errors import ORG_RESPONSES
from app.services import audit
from app.services.organizations import OrgContext

router = APIRouter(prefix="/orgs/{org_id}/audit", tags=["audit"])

Reader = Annotated[OrgContext, Depends(require_permission("audit:read"))]


@router.get(
    "",
    response_model=Page[AuditOut],
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="What happened in this organization, newest first",
)
async def org_audit(
    context: Reader,
    session: DbSession,
    query: Annotated[AuditQuery, Query()],
) -> Page[AuditOut]:
    found = await audit.list_for_org(session, context.organization_id, query.filters(), query)
    items = [AuditOut.model_validate(entry) for entry in found.items]
    return Page(items=items, total=found.total, limit=query.limit, offset=query.offset)
