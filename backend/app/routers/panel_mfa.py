"""Panel TOTP endpoints: enrolment, sign-in verification, recovery codes, step-up (SEC-044, SEC-045).

Thin shell over `MfaService`. Enrolment and verification accept a session
whose MFA step is still open (`PendingMfaSession`); step-up needs a fully
signed-in one. All sit behind the CSRF check.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import AdminSession, PendingMfaSession, require_csrf

router = APIRouter(prefix="/admin/api/auth/mfa", tags=["panel-mfa"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
CODE_ERRORS: dict[int | str, dict[str, str]] = {
    400: PROBLEM,
    401: PROBLEM,
    403: PROBLEM,
    409: PROBLEM,
    429: PROBLEM,
    503: PROBLEM,
}


class TotpCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^[0-9]{6}$")


class RecoveryCodeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=32)


class EnrollmentOut(BaseModel):
    secret: str
    otpauth_uri: str


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


class RecoveryUsedOut(BaseModel):
    remaining_recovery_codes: int


@router.post("/totp/setup", responses=CODE_ERRORS)
async def totp_setup(request: Request, principal: PendingMfaSession) -> EnrollmentOut:
    enrollment = await request.app.state.mfa.begin_enrollment(principal)
    return EnrollmentOut(secret=enrollment.secret, otpauth_uri=enrollment.otpauth_uri)


@router.post("/totp/confirm", responses=CODE_ERRORS)
async def totp_confirm(request: Request, body: TotpCodeIn, principal: PendingMfaSession) -> RecoveryCodesOut:
    return RecoveryCodesOut(recovery_codes=await request.app.state.mfa.confirm_enrollment(principal, body.code))


@router.post("/totp/verify", status_code=204, responses=CODE_ERRORS)
async def totp_verify(request: Request, body: TotpCodeIn, principal: PendingMfaSession) -> Response:
    await request.app.state.mfa.verify(principal, body.code)
    return Response(status_code=204)


@router.post("/recovery", responses=CODE_ERRORS)
async def recovery(request: Request, body: RecoveryCodeIn, principal: PendingMfaSession) -> RecoveryUsedOut:
    remaining = await request.app.state.mfa.use_recovery_code(principal, body.code)
    return RecoveryUsedOut(remaining_recovery_codes=remaining)


@router.post("/step-up", status_code=204, responses=CODE_ERRORS)
async def step_up(request: Request, body: TotpCodeIn, principal: AdminSession) -> Response:
    await request.app.state.mfa.step_up(principal, body.code)
    return Response(status_code=204)
