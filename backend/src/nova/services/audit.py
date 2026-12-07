from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from nova.models import AuditLog
from nova.security.redact import redact


def audit(db: Session, user_id: str | None, action: str, **detail: Any) -> None:
    """Append an audit entry (caller commits). String values are redacted."""
    clean = {k: redact(v) if isinstance(v, str) else v for k, v in detail.items()}
    db.add(AuditLog(user_id=user_id, action=action, detail=clean))
