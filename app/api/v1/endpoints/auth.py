
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.user import User
from app.models.user_session import UserSession

router = APIRouter(prefix="/auth", tags=["Authentication"])

STATE_COOKIE = "vexora_oauth_state"
SESSION_COOKIE = "vexora_session"
SESSION_DURATION = timedelta(days=30)
STATE_DURATION = 600

GITHUB_API_URL = "https://api.github.com"


def _cookie_options() -> dict:
    return {
        "httponly": True,
        "secure": settings.APP_ENV.lower() == "production",
        "samesite": "lax",
    }


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@router.get("/github/login")
def github_login():
    if not settings.GITHUB_CLIENT_ID:
        raise HTTPException(
            status_code=503,
            detail="GitHub OAuth is not configured",
        )

    state = secrets.token_urlsafe(32)

    params = {
        "client_id": settings.GITHUB_CLIENT_ID,
        "redirect_uri": settings.GITHUB_REDIRECT_URI,
        "scope": "read:user user:email",
        "state": state,
    }

    response = RedirectResponse(
        url=f"https://github.com/login/oauth/authorize?{urlencode(params)}",
        status_code=302,
    )

    response.set_cookie(
        key=STATE_COOKIE,
        value=state,
        max_age=STATE_DURATION,
        path="/api/v1/auth/github/callback",
        **_cookie_options(),
    )

    return response


@router.get("/github/callback")
async def github_callback(
    request: Request,
    response: Response,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    expected_state = request.cookies.get(STATE_COOKIE)

    if not state or not expected_state or not secrets.compare_digest(
        state, expected_state
    ):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")

    response.delete_cookie(
        key=STATE_COOKIE,
        path="/api/v1/auth/github/callback",
    )

    if error:
        raise HTTPException(
            status_code=400,
            detail="GitHub authorization was not granted",
        )

    if not code:
        raise HTTPException(status_code=400, detail="Missing OAuth code")

    if not settings.GITHUB_CLIENT_ID or not settings.GITHUB_CLIENT_SECRET:
        raise HTTPException(
            status_code=503,
            detail="GitHub OAuth is not configured",
        )

    async with httpx.AsyncClient(timeout=15.0) as client:
        token_response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": settings.GITHUB_CLIENT_ID,
                "client_secret": settings.GITHUB_CLIENT_SECRET,
                "code": code,
                "redirect_uri": settings.GITHUB_REDIRECT_URI,
            },
        )
        token_response.raise_for_status()
        token_data = token_response.json()

        access_token = token_data.get("access_token")
        if not access_token:
            raise HTTPException(
                status_code=400,
                detail="GitHub did not return an access token",
            )

        github_headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        user_response = await client.get(
            f"{GITHUB_API_URL}/user",
            headers=github_headers,
        )
        user_response.raise_for_status()
        github_user = user_response.json()

        email = github_user.get("email")

        if not email:
            email_response = await client.get(
                f"{GITHUB_API_URL}/user/emails",
                headers=github_headers,
            )
            email_response.raise_for_status()

            emails = email_response.json()
            primary_email = next(
                (
                    item["email"]
                    for item in emails
                    if item.get("primary") and item.get("verified")
                ),
                None,
            )
            email = primary_email

    github_id = github_user.get("id")
    github_login = github_user.get("login")

    if not github_id or not github_login:
        raise HTTPException(
            status_code=502,
            detail="Invalid GitHub user response",
        )

    user = db.scalar(
        select(User).where(User.github_id == github_id)
    )

    if user is None:
        user = User(
            github_id=github_id,
            github_login=github_login,
            email=email,
            avatar_url=github_user.get("avatar_url"),
        )
        db.add(user)
    else:
        user.github_login = github_login
        user.email = email
        user.avatar_url = github_user.get("avatar_url")

    session_token = secrets.token_urlsafe(48)
    expires_at = datetime.now(timezone.utc) + SESSION_DURATION

    db.add(
        UserSession(
            user=user,
            token_hash=_hash_token(session_token),
            expires_at=expires_at,
        )
    )

    db.commit()

    response.set_cookie(
        key=SESSION_COOKIE,
        value=session_token,
        max_age=int(SESSION_DURATION.total_seconds()),
        path="/",
        **_cookie_options(),
    )

    return {
        "authenticated": True,
        "user": {
            "id": user.id,
            "github_id": user.github_id,
            "github_login": user.github_login,
            "email": user.email,
            "avatar_url": user.avatar_url,
        },
    }


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    token = request.cookies.get(SESSION_COOKIE)

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    user_session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash == _hash_token(token),
            UserSession.revoked_at.is_(None),
        )
    )

    if user_session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
        )

    expires_at = user_session.expires_at

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired",
        )

    return user_session.user


@router.get("/me")
def get_me(
    current_user: User = Depends(get_current_user),
):
    return {
        "id": current_user.id,
        "github_id": current_user.github_id,
        "github_login": current_user.github_login,
        "email": current_user.email,
        "avatar_url": current_user.avatar_url,
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    token = request.cookies.get(SESSION_COOKIE)

    if token:
        user_session = db.scalar(
            select(UserSession).where(
                UserSession.token_hash == _hash_token(token),
                UserSession.revoked_at.is_(None),
            )
        )

        if user_session:
            user_session.revoked_at = datetime.now(timezone.utc)
            db.commit()

    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=settings.APP_ENV.lower() == "production",
        samesite="lax",
    )

    return {"message": "Logged out successfully"}
