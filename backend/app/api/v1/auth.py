"""Opt-in auth router. Never mount without a trusted service and abuse controls."""
from secrets import compare_digest

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from app.services.accounts import AuthRejected
from app.services.mail import MailDeliveryError

COOKIE = "lcs_session"


class EmailBody(BaseModel):
    email: str = Field(max_length=254)


class Credentials(EmailBody):
    password: SecretStr


class Registration(EmailBody):
    password: SecretStr | None = None
    invite: SecretStr | None = None


class TokenBody(BaseModel):
    token: SecretStr


class Verification(TokenBody):
    password: SecretStr | None = None


class ResetBody(TokenBody):
    password: SecretStr


def build_auth_router(service, *, origin, secure_cookie=True, limiter=None, invite=None, activation=False):
    router = APIRouter(prefix="/api/v1/auth", tags=["Auth"])

    def guard(request):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "origin rejected")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "JSON required")
        if limiter is not None and not limiter.allow(request.client.host if request.client else "unknown"):
            raise HTTPException(429, "too many requests", headers={"Retry-After": "60"})

    def call(fn, *args):
        try:
            return fn(*args)
        except MailDeliveryError:
            # Generic acceptance avoids directly exposing account existence on SMTP failure.
            return None
        except (AuthRejected, ValueError):
            raise HTTPException(400, "invalid request or credentials") from None

    def session(request):
        token = request.cookies.get(COOKIE)
        if not token:
            raise HTTPException(401, "authentication required")
        return token

    @router.post("/register", status_code=202)
    def register(body: Registration, request: Request):
        guard(request)
        if invite is not None and (not body.invite or not compare_digest(
            body.invite.get_secret_value().encode(), invite.encode()
        )):
            raise HTTPException(403, "invalid invitation")
        if activation:
            if body.password is not None or not body.invite:
                raise HTTPException(400,"invitation and email only")
            call(service.enroll,body.email,body.invite.get_secret_value())
        elif body.password is None:
            raise HTTPException(400,"password required")
        else:
            call(service.register, body.email, body.password.get_secret_value())
        return {"accepted": True}

    @router.post("/resend-verification", status_code=202)
    def resend(body: EmailBody, request: Request):
        guard(request)
        call(service.resend_verification, body.email)
        return {"accepted": True}

    @router.post("/verify-email")
    def verify(body: Verification, request: Request):
        guard(request)
        if activation:
            if not body.password:
                raise HTTPException(400,"choose a password")
            call(service.activate,body.token.get_secret_value(),body.password.get_secret_value())
        else:
            call(service.verify_email, body.token.get_secret_value())
        return {"ok": True}

    @router.post("/login")
    def login(body: Credentials, request: Request, response: Response):
        guard(request)
        token = call(service.login, body.email, body.password.get_secret_value())
        response.set_cookie(COOKIE, token, max_age=604800, httponly=True,
                            secure=secure_cookie, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        return {"ok": True}

    @router.get("/me")
    def me(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        try:
            return service.current_user(session(request))
        except (AuthRejected, ValueError):
            raise HTTPException(401, "authentication required") from None

    @router.post("/logout")
    def logout(request: Request, response: Response):
        guard(request)
        token = request.cookies.get(COOKIE)
        if token:
            try:
                service.logout(token)
            except ValueError:
                pass
        response.delete_cookie(COOKIE, path="/", secure=secure_cookie, httponly=True, samesite="lax")
        return {"ok": True}

    @router.post("/forgot-password", status_code=202)
    def forgot(body: EmailBody, request: Request):
        guard(request)
        call(service.forgot_password, body.email)
        return {"accepted": True}

    @router.post("/reset-password")
    def reset(body: ResetBody, request: Request):
        guard(request)
        call(service.reset_password, body.token.get_secret_value(), body.password.get_secret_value())
        return {"ok": True}

    return router
