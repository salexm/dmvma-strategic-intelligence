"""User access. Administrators cannot change themselves, so one administrator always remains."""

from __future__ import annotations

import uuid

from sqlalchemy import select, text

from dmvma_intel.api import schemas as out
from dmvma_intel.api.deps import Context
from dmvma_intel.api.errors import ApiError, not_found
from dmvma_intel.models import UserRole, UserRoleEvent


def _access(row: UserRole) -> out.UserAccess:
    return out.UserAccess(user_id=row.user_id, email=row.email, role=row.role,
                          updated_at=row.updated_at)


def users(ctx: Context) -> list[out.UserAccess]:
    return [_access(r) for r in ctx.session.scalars(select(UserRole).order_by(UserRole.email))]


def events(ctx: Context) -> list[out.RoleEvent]:
    return [out.RoleEvent(actor_user_id=e.actor_user_id, target_email=e.target_email,
                          old_role=e.old_role, new_role=e.new_role, at=e.created_at)
            for e in ctx.session.scalars(select(UserRoleEvent)
                                         .order_by(UserRoleEvent.id.desc()).limit(200))]


def _target(ctx: Context, user_id: uuid.UUID) -> UserRole:
    # One change at a time. The caller's role is read again after the lock: two administrators
    # removing each other at the same moment cannot leave nobody in charge.
    ctx.session.execute(text("SELECT pg_advisory_xact_lock(hashtext('dmvma_user_roles'))"))
    if ctx.session.scalar(text("SELECT app_role()")) != "admin":
        raise ApiError(403, "forbidden", "This needs the admin role")
    if user_id == ctx.user.user_id:
        raise ApiError(409, "own_access", "You cannot change your own access")
    row = ctx.session.get(UserRole, user_id, populate_existing=True)
    if row is None:
        raise not_found("User")
    return row


def _record(ctx: Context, row: UserRole, new_role: str | None) -> None:
    ctx.session.add(UserRoleEvent(actor_user_id=ctx.user.user_id, target_user_id=row.user_id,
                                  target_email=row.email, old_role=row.role, new_role=new_role))


def change_role(ctx: Context, user_id: uuid.UUID, role: str) -> out.UserAccess:
    row = _target(ctx, user_id)
    if row.role != role:
        _record(ctx, row, role)
        row.role = role
        ctx.session.flush()
        ctx.session.refresh(row)
    result = _access(row)
    ctx.commit()
    return result


def remove(ctx: Context, user_id: uuid.UUID) -> None:
    row = _target(ctx, user_id)
    _record(ctx, row, None)
    ctx.session.delete(row)
    ctx.commit()
