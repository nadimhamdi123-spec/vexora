
import httpx

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy import select

from app.db.session import get_db
from app.integrations.github.client import get_installation_repositories
from app.services import project_service
from app.integrations.github.webhooks import verify_webhook_signature
from app.api.v1.endpoints.auth import get_current_user
from app.models.github_installation import GitHubInstallation
from app.integrations.github.auth import create_github_app_jwt

router = APIRouter(
    prefix="/integrations/github",
    tags=["GitHub Integration"],
)


@router.get("/repositories")
def list_github_repositories(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    installation = db.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.user_id == current_user.id
        )
    )

    if installation is None:
        raise HTTPException(
            status_code=404,
            detail="No GitHub installation found for this user",
        )

    try:
        repositories = get_installation_repositories(
            installation.github_installation_id
        )

        return {
            "total": len(repositories),
            "repositories": repositories,
        }

    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve repositories from GitHub",
        ) from exc

@router.post("/synchronize")
def synchronize_github_repositories(
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    installation = db.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.user_id == current_user.id
        )
    )

    if installation is None:
        raise HTTPException(
            status_code=404,
            detail="No GitHub installation found for this user",
        )

    try:
        return project_service.synchronize_github_projects(
            db,
            user_id=current_user.id,
            installation=installation,
        )

    except PermissionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except httpx.HTTPError as exc:
        db.rollback()
        raise HTTPException(
            status_code=502,
            detail="Unable to synchronize repositories from GitHub",
        ) from exc

    except Exception:
        db.rollback()
        raise

@router.get("/setup/callback")
def github_installation_callback(
    installation_id: int,
    setup_action: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Register a GitHub App installation for the authenticated user.
    """

    if setup_action not in {"install", "update"}:
        raise HTTPException(
            status_code=400,
            detail="Invalid GitHub installation action",
        )

    try:
        app_jwt = create_github_app_jwt()

        response = httpx.get(
            f"https://api.github.com/app/installations/{installation_id}",
            headers={
                "Authorization": f"Bearer {app_jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=15.0,
        )

        response.raise_for_status()
        installation_data = response.json()

    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail="Unable to retrieve GitHub installation",
        ) from exc

    account = installation_data.get("account")

    if not account or not all(
        account.get(field) for field in ("id", "login", "type")
    ):
        raise HTTPException(
            status_code=502,
            detail="Invalid GitHub installation response",
        )

    installation = db.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.github_installation_id == installation_id
        )
    )

    if installation is not None:
        if installation.user_id != current_user.id:
            raise HTTPException(
                status_code=409,
                detail="This GitHub installation belongs to another user",
            )

        installation.account_id = account["id"]
        installation.account_login = account["login"]
        installation.account_type = account["type"]

    else:
        installation = GitHubInstallation(
            github_installation_id=installation_id,
            account_id=account["id"],
            account_login=account["login"],
            account_type=account["type"],
            user_id=current_user.id,
        )
        db.add(installation)

    db.commit()
    db.refresh(installation)

    return {
        "status": "connected",
        "installation_id": installation.github_installation_id,
        "account_login": installation.account_login,
        "account_type": installation.account_type,
    }

@router.post("/webhook")
async def github_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Receive GitHub webhook events and scope operations to an installation.
    """

    payload = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")

    if not verify_webhook_signature(payload, signature):
        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature",
        )

    event = request.headers.get("X-GitHub-Event")

    try:
        data = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON payload",
        ) from exc

    if event not in {"push", "repository"}:
        return {
            "status": "ignored",
            "event": event,
        }

    repository = data.get("repository")

    if not repository or not repository.get("id"):
        raise HTTPException(
            status_code=400,
            detail="Missing repository information",
        )

    installation_data = data.get("installation")
    installation_id = (
        installation_data.get("id")
        if isinstance(installation_data, dict)
        else None
    )

    if not installation_id:
        raise HTTPException(
            status_code=400,
            detail="Missing GitHub installation information",
        )

    installation = db.scalar(
        select(GitHubInstallation).where(
            GitHubInstallation.github_installation_id == installation_id
        )
    )

    if installation is None:
        raise HTTPException(
            status_code=404,
            detail="GitHub installation not found",
        )

    action = data.get("action")

    if event == "repository" and action == "deleted":
        try:
            deleted = project_service.delete_github_project(
                db,
                repository["id"],
                installation,
            )
        except Exception:
            db.rollback()
            raise

        return {
            "status": "deleted" if deleted else "not_found",
            "repository_id": repository["id"],
        }

    if event == "repository" and action != "edited":
        return {
            "status": "ignored",
            "event": event,
            "action": action,
        }

    try:
        project = project_service.synchronize_github_project(
            db,
            repository["id"],
            installation,
        )

    except PermissionError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except httpx.HTTPError as exc:
        db.rollback()
        raise HTTPException(
            status_code=502,
            detail="Unable to synchronize repository from GitHub",
        ) from exc

    except Exception:
        db.rollback()
        raise

    return {
        "status": "synchronized",
        "event": event,
        "repository": project.name,
        "repository_id": project.github_repo_id,
    }