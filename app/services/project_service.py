
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.project import Project
from app.schemas.project import ProjectCreate, ProjectUpdate
from app.integrations.github.client import (
    get_installation_repositories,
    get_repository_by_id,
)
from app.models.github_installation import GitHubInstallation

def create_project(
    db: Session,
    data: ProjectCreate,
    user_id: str,
) -> Project:
    project = Project(
        **data.model_dump(),
        user_id=user_id,
    )

    db.add(project)
    db.commit()
    db.refresh(project)

    return project


def get_projects(
    db: Session,
    user_id: str,
) -> list[Project]:
    statement = (
        select(Project)
        .where(Project.user_id == user_id)
        .order_by(Project.created_at.desc())
    )

    return list(db.scalars(statement).all())


def get_project(
    db: Session,
    project_id: str,
    user_id: str,
) -> Project | None:
    statement = select(Project).where(
        Project.id == project_id,
        Project.user_id == user_id,
    )

    return db.scalar(statement)


def update_project(
    db: Session,
    project: Project,
    data: ProjectUpdate,
) -> Project:
    updates = data.model_dump(exclude_unset=True)

    for field, value in updates.items():
        setattr(project, field, value)

    db.commit()
    db.refresh(project)

    return project


def delete_project(db: Session, project: Project) -> None:
    db.delete(project)
    db.commit()



def synchronize_github_projects(
    db: Session,
    user_id: str,
    installation: GitHubInstallation,
) -> dict:
    repositories = get_installation_repositories(
        installation.github_installation_id
    )

    created = 0
    updated = 0

    try:
        for repo in repositories:
            project = db.scalar(
                select(Project).where(
                    Project.github_repo_id == repo["id"]
                )
            )


            if project is not None:
                if project.user_id is None and project.installation_id is None:
                    # Adopt a legacy project returned by this installation.
                    project.user_id = user_id
                    project.installation_id = installation.id

                elif project.user_id != user_id:
                    raise PermissionError(
                        "This repository belongs to another user"
                    )

                elif project.installation_id not in (None, installation.id):
                    raise PermissionError(
                        "This repository belongs to another installation"
                    )

                elif project.installation_id is None:
                    project.installation_id = installation.id

            if project is None:
                project = Project(
                    name=repo["name"],
                    description=repo.get("description"),
                    git_url=repo["html_url"],
                    default_branch=repo["default_branch"],
                    github_repo_id=repo["id"],
                    installation_id=installation.id,
                    user_id=user_id,
                    is_private=repo["private"],
                    primary_language=repo.get("primary_language"),
                    languages=repo.get("languages"),
                    readme=repo.get("readme"),
                )
                db.add(project)
                created += 1

            else:
                project.name = repo["name"]
                project.description = repo.get("description")
                project.git_url = repo["html_url"]
                project.default_branch = repo["default_branch"]
                project.is_private = repo["private"]
                project.primary_language = repo.get("primary_language")
                project.languages = repo.get("languages")
                project.readme = repo.get("readme")
                updated += 1

        db.commit()

        return {
            "total": len(repositories),
            "created": created,
            "updated": updated,
        }

    except Exception:
        db.rollback()
        raise


def synchronize_github_project(
    db: Session,
    repository_id: int,
    installation: GitHubInstallation,
) -> Project:
    """
    Synchronize one repository only if it belongs to this installation.
    """

    repo = get_repository_by_id(repository_id)

    try:
        project = db.scalar(
            select(Project).where(
                Project.github_repo_id == repository_id
            )
        )

        if project is not None:
            if project.installation_id != installation.id:
                raise PermissionError(
                    "This repository belongs to another installation"
                )

            if project.user_id != installation.user_id:
                raise PermissionError(
                    "This repository belongs to another user"
                )

            project.name = repo["name"]
            project.description = repo.get("description")
            project.git_url = repo["html_url"]
            project.default_branch = repo["default_branch"]
            project.is_private = repo["private"]
            project.primary_language = repo.get("primary_language")
            project.languages = repo.get("languages")
            project.readme = repo.get("readme")

        else:
            project = Project(
                name=repo["name"],
                description=repo.get("description"),
                git_url=repo["html_url"],
                default_branch=repo["default_branch"],
                github_repo_id=repo["id"],
                installation_id=installation.id,
                user_id=installation.user_id,
                is_private=repo["private"],
                primary_language=repo.get("primary_language"),
                languages=repo.get("languages"),
                readme=repo.get("readme"),
            )
            db.add(project)

        db.commit()
        db.refresh(project)

        return project

    except Exception:
        db.rollback()
        raise


def delete_github_project(
    db: Session,
    repository_id: int,
    installation: GitHubInstallation,
) -> bool:
    """
    Delete a repository only if it belongs to this installation.
    """

    try:
        project = db.scalar(
            select(Project).where(
                Project.github_repo_id == repository_id,
                Project.installation_id == installation.id,
                Project.user_id == installation.user_id,
            )
        )

        if project is None:
            return False

        db.delete(project)
        db.commit()

        return True

    except Exception:
        db.rollback()
        raise

def delete_github_project(
    db: Session,
    repository_id: int,
) -> bool:
    """
    Delete a project using its GitHub repository ID.
    Return True if deleted, False if not found.
    """
    try:
        project = db.scalar(
            select(Project).where(
                Project.github_repo_id == repository_id
            )
        )

        if project is None:
            return False

        db.delete(project)
        db.commit()

        return True

    except Exception:
        db.rollback()
        raise