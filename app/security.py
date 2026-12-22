import hmac
import re
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import User

settings = get_settings()
bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_access_token(user: User) -> str:
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "admin": user.is_admin,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=settings.JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
) -> User:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentification requise")
    try:
        payload = jwt.decode(creds.credentials, settings.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Jeton invalide ou expiré")
    user = db.get(User, int(payload["sub"]))
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Utilisateur introuvable")
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Accès réservé aux administrateurs")
    return user


# The offline invoicing program authenticates with X-Sync-Key instead of a login, and only for what it syncs.
_SYNC_SCOPE = (
    ("GET", re.compile(r"^/api/admin/(leads|documents)(/\d+)?$")),
    ("POST", re.compile(r"^/api/admin/(leads|documents|documents/\d+/pay)$")),
    ("PATCH", re.compile(r"^/api/admin/leads/\d+$")),
    ("GET", re.compile(r"^/api/admin/settings$")),
)


def require_admin_or_sync(
    request: Request,
    x_sync_key: str | None = Header(None),
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    key = get_settings().FACTURATION_SYNC_KEY
    if x_sync_key:
        allowed = any(request.method == m and rx.match(request.url.path) for m, rx in _SYNC_SCOPE)
        if not key or not hmac.compare_digest(x_sync_key.encode(), key.encode()) or not allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Clé de synchronisation refusée")
        admin = db.query(User).filter(User.is_admin.is_(True)).order_by(User.id).first()
        if not admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Aucun administrateur")
        return admin
    return require_admin(get_current_user(creds, db))
