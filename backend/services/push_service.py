"""Web Push (VAPID) Notification Service for ParshAgent PWA & Desktop Browsers."""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("facets.push")


def _generate_vapid_pair() -> tuple[str, str]:
    """Generate a URL-safe base64 EC P-256 VAPID keypair."""
    from py_vapid import Vapid
    from cryptography.hazmat.primitives import serialization

    v = Vapid()
    v.generate_keys()
    raw_priv = v.private_key.private_numbers().private_value.to_bytes(32, "big")
    raw_pub = v.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    priv_b64 = base64.urlsafe_b64encode(raw_priv).rstrip(b"=").decode("ascii")
    pub_b64 = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode("ascii")
    return pub_b64, priv_b64


def get_vapid_keys(db: Optional[Session] = None) -> tuple[str, str, str]:
    """Return (public_key, private_key, subject). Auto-generates & stores in Setting table if missing."""
    pub = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    priv = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    subject = os.environ.get("VAPID_SUBJECT", "mailto:admin@parshwebcraft.com").strip()

    if pub and priv:
        return pub, priv, subject

    close_db = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        close_db = True

    try:
        from models import Setting
        row = db.query(Setting).filter(Setting.key == "vapid_keys").first()
        if row and row.value:
            data = json.loads(row.value)
            if data.get("public_key") and data.get("private_key"):
                return data["public_key"], data["private_key"], data.get("subject", subject)

        pub_gen, priv_gen = _generate_vapid_pair()
        val = json.dumps({
            "public_key": pub_gen,
            "private_key": priv_gen,
            "subject": subject,
        })
        if row:
            row.value = val
        else:
            db.add(Setting(key="vapid_keys", value=val))
        db.commit()
        logger.info("Generated and persisted VAPID Web Push keys in Setting table.")
        return pub_gen, priv_gen, subject
    except Exception as e:  # noqa: BLE001
        logger.error("Failed to load/generate VAPID keys: %s", e)
        return "", "", subject
    finally:
        if close_db:
            db.close()


def send_push_to_subscriptions(
    db: Session,
    subs: list,
    *,
    title: str,
    body: str,
    url: str = "/whatsapp",
    tag: Optional[str] = None,
    category: str = "general",
    extra: Optional[Dict[str, Any]] = None,
) -> int:
    """Dispatch Web Push notification to a list of PushSubscription ORM objects."""
    if not subs:
        return 0

    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        logger.warning("pywebpush not installed; skipping Web Push delivery.")
        return 0

    _, priv_key, subject = get_vapid_keys(db)
    if not priv_key:
        return 0

    payload_dict: Dict[str, Any] = {
        "title": title[:120],
        "body": body[:240],
        "url": url or "/whatsapp",
        "tag": tag or f"parshagent-{category}",
        "category": category,
        "icon": "/images/ParshAgent_icon_only.png",
        "badge": "/images/ParshAgent_icon_only.png",
    }
    if extra:
        payload_dict["extra"] = extra

    payload_json = json.dumps(payload_dict)
    sent = 0
    stale_ids = []

    for sub in subs:
        sub_info = {
            "endpoint": sub.endpoint,
            "keys": {
                "p256dh": sub.p256dh,
                "auth": sub.auth,
            },
        }
        try:
            webpush(
                subscription_info=sub_info,
                data=payload_json,
                vapid_private_key=priv_key,
                vapid_claims={"sub": subject},
                ttl=3600,
            )
            sent += 1
        except WebPushException as ex:
            status = getattr(getattr(ex, "response", None), "status_code", None)
            if status in (404, 410):
                stale_ids.append(sub.id)
                logger.info("Removing expired push subscription id=%s (HTTP %s)", sub.id, status)
            else:
                logger.warning("WebPush failed for sub %s (status=%s): %s", sub.id, status, ex)
        except Exception as e:  # noqa: BLE001
            logger.warning("WebPush error for sub %s: %s", sub.id, e)

    if stale_ids:
        try:
            from models import PushSubscription
            db.query(PushSubscription).filter(PushSubscription.id.in_(stale_ids)).delete(synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()

    return sent


def send_push_to_company(
    db: Session,
    company_id: Optional[str],
    *,
    title: str,
    body: str,
    url: str = "/whatsapp",
    tag: Optional[str] = None,
    category: str = "general",
    extra: Optional[Dict[str, Any]] = None,
) -> int:
    """Send Web Push to all subscribed devices in a company."""
    from models import PushSubscription

    q = db.query(PushSubscription)
    if company_id:
        q = q.filter(PushSubscription.company_id == company_id)
    subs = q.all()
    if not subs and company_id:
        # Fallback: also notify users without explicit company_id filter if none found
        subs = db.query(PushSubscription).all()
    return send_push_to_subscriptions(
        db,
        subs,
        title=title,
        body=body,
        url=url,
        tag=tag,
        category=category,
        extra=extra,
    )


def send_push_to_user(
    db: Session,
    user_id: int,
    *,
    title: str,
    body: str,
    url: str = "/whatsapp",
    tag: Optional[str] = None,
    category: str = "test",
) -> int:
    """Send Web Push to all subscribed devices of a specific user."""
    from models import PushSubscription

    subs = db.query(PushSubscription).filter(PushSubscription.user_id == user_id).all()
    return send_push_to_subscriptions(
        db,
        subs,
        title=title,
        body=body,
        url=url,
        tag=tag,
        category=category,
    )
