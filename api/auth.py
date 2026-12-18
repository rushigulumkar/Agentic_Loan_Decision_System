"""Bearer service/user credentials with server-owned tenant and role assignments."""
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


@dataclass(frozen=True)
class Principal:
    user_id: str
    tenant_id: str
    roles: tuple[str, ...]


bearer = HTTPBearer(auto_error=False)


def authenticated_principal(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Bearer authentication required", headers={"WWW-Authenticate": "Bearer"})
    try:
        identities = json.loads(os.environ["LOAN_API_IDENTITIES"])
        if not isinstance(identities, list) or not identities: raise ValueError()
        hashes=[]
        for entry in identities:
            value=entry["token_sha256"]
            if len(value)!=64 or any(c not in "0123456789abcdef" for c in value):raise ValueError()
            if not isinstance(entry["roles"],list) or not entry["user_id"] or not entry["tenant_id"]:raise ValueError()
            if not set(entry["roles"]) <= {"integrator","reviewer","supervisor","auditor"}:raise ValueError()
            hashes.append(value)
        if len(set(hashes))!=len(hashes):raise ValueError()
        hashed = hashlib.sha256(credentials.credentials.encode()).hexdigest()
        for entry in identities:
            if hmac.compare_digest(hashed, entry["token_sha256"]):
                if not entry["user_id"] or not entry["tenant_id"] or not set(entry["roles"]) <= {"integrator","reviewer","supervisor","auditor"}: raise ValueError()
                return Principal(entry["user_id"], entry["tenant_id"], tuple(entry["roles"]))
    except (KeyError, ValueError, TypeError):
        raise HTTPException(503, "Authentication configuration unavailable")
    raise HTTPException(401, "Invalid credential", headers={"WWW-Authenticate": "Bearer"})


def require(*roles):
    def permission(principal: Principal = Depends(authenticated_principal)):
        if not set(roles).intersection(principal.roles):
            raise HTTPException(403, "Role does not permit this operation")
        return principal
    return permission
