"""Dependencies for endpoints using the persisted login session."""
import hashlib
from datetime import datetime

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AdminUser, LoginSession
from app.db.session import get_db

bearer = HTTPBearer(auto_error=False)


def current_user(auth: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)):
    if auth and auth.scheme.lower() == "bearer" and len(auth.credentials) == 64:
        digest = hashlib.sha256(auth.credentials.encode()).hexdigest()
        user = db.scalar(select(AdminUser).join(LoginSession, LoginSession.user_id == AdminUser.id).where(
            LoginSession.token_hash == digest, LoginSession.expires_at > datetime.utcnow(), AdminUser.is_active == 1
        ))
        if user:
            return user
    raise HTTPException(401, "请重新登录。", headers={"WWW-Authenticate": "Bearer"})


def require_admin(user: AdminUser = Depends(current_user)):
    if user.role != "admin":
        raise HTTPException(403, "只有管理员可以修改服务配置或测试连接。")
    return user
