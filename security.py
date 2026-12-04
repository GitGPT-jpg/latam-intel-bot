"""Fail-closed authentication for management and WhatsApp callbacks."""

import hashlib
import hmac

from fastapi import Header, HTTPException

from config import config


async def require_admin(authorization: str | None = Header(default=None)) -> None:
    if not config.ADMIN_API_TOKEN:
        raise HTTPException(503, "Management API is not configured.")
    expected = f"Bearer {config.ADMIN_API_TOKEN}"
    if not authorization or not hmac.compare_digest(
        authorization.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(
            401, "Invalid management credentials.", headers={"WWW-Authenticate": "Bearer"}
        )


def verify_webhook_signature(body: bytes, signature: str | None) -> bool:
    if not config.WHATSAPP_APP_SECRET or not signature:
        return False
    expected = (
        "sha256="
        + hmac.new(config.WHATSAPP_APP_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()
    )
    return hmac.compare_digest(signature.encode("utf-8"), expected.encode("utf-8"))
