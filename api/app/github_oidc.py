"""Recognise the scheduled GitHub Actions workflow by its OIDC token, so no shared secret is
needed. GitHub signs a short-lived JWT naming the repository, workflow file, branch and event;
the signature is checked against GitHub's published keys.
"""

from functools import lru_cache
from typing import Any

import jwt

ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = f"{ISSUER}/.well-known/jwks"
AUDIENCE = "voxfin-reminders"  # must match the workflow's token request
WORKFLOW_FILE = ".github/workflows/reminders.yml"
EVENTS = {"schedule", "workflow_dispatch"}


@lru_cache
def _jwks() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600, timeout=10)


# Tests swap this for a function that returns their own signing key.
def signing_key(token: str) -> Any:
    return _jwks().get_signing_key_from_jwt(token).key


def is_reminder_workflow(token: str, repository: str) -> bool:
    """True only for reminders.yml on main of `repository`, run by schedule or by hand."""
    if not repository or not token:
        return False
    try:
        claims = jwt.decode(
            token,
            signing_key(token),
            algorithms=["RS256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except (jwt.PyJWTError, OSError, ValueError):
        return False
    return (
        claims.get("repository", "").lower() == repository.lower()
        and claims.get("ref") == "refs/heads/main"
        and claims.get("workflow_ref", "").lower()
        == f"{repository}/{WORKFLOW_FILE}@refs/heads/main".lower()
        and claims.get("event_name") in EVENTS
    )
