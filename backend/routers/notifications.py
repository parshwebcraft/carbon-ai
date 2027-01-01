from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import Notification, PushSubscription, User
from schemas import NotificationOut
from deps import get_current_user
from services import push_service, alert_service

router = APIRouter(prefix="/notifications", tags=["notifications"])


class PushKeysIn(BaseModel):
    p256dh: str
    auth: str


class PushSubscribeIn(BaseModel):
    endpoint: str
    keys: PushKeysIn


class PushUnsubscribeIn(BaseModel):
    endpoint: str


class AlertsStatusIn(BaseModel):
    paused: bool


@router.get("/alerts-status")
def get_alerts_status(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"paused": alert_service.are_auto_alerts_paused(db)}


@router.post("/alerts-status")
def update_alerts_status(
    payload: AlertsStatusIn,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    state = alert_service.set_auto_alerts_paused(payload.paused, db)
    return {"ok": True, "paused": state}


@router.get("", response_model=List[NotificationOut])
def list_notifications(db: Session = Depends(get_db), me: User = Depends(get_current_user)):
    items = (db.query(Notification)
               .filter(Notification.user_id == me.id)
               .order_by(Notification.created_at.desc())
               .limit(50)
               .all())
    return [NotificationOut.model_validate(n) for n in items]


@router.get("/vapid-public-key")
def get_vapid_public_key(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    pub, _, _ = push_service.get_vapid_keys(db)
    return {"public_key": pub}


@router.post("/subscribe")
def subscribe_push(
    payload: PushSubscribeIn,
    request: Request,
    db: Session = Depends(get_db),
    me: User = Depends(get_current_user),
):
    endpoint = payload.endpoint.strip()
    if not endpoint:
        raise HTTPException(400, "Missing push endpoint")

    ua = (request.headers.get("user-agent") or "")[:255]
    existing = db.query(PushSubscription).filter(PushSubscription.endpoint == endpoint).first()
    if existing:
        existing.user_id = me.id
        existing.company_id = me.company_id
        existing.p256dh = payload.keys.p256dh
        existing.auth = payload.keys.auth
        existing.user_agent = ua
    else:
        db.add(PushSubscription(
            user_id=me.id,
            company_id=me.company_id,
            endpoint=endpoint,
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
            user_agent=ua,
        ))
    db.commit()
    return {"ok": True}


@router.post("/unsubscribe")
def unsubscribe_push(
    payload: PushUnsubscribeIn,
    db: Session = Depends(get_db),
    me: User = Depends(get_current_user),
):
    db.query(PushSubscription).filter(
        PushSubscription.endpoint == payload.endpoint.strip(),
        PushSubscription.user_id == me.id,
    ).delete(synchronize_session=False)
    db.commit()
    return {"ok": True}


@router.post("/test")
def test_notification(db: Session = Depends(get_db), me: User = Depends(get_current_user)):
    n = Notification(
        user_id=me.id,
        title="🔔 ParshAgent Alerts Active!",
        message="You will now get instant notifications on WhatsApp leads, messages, and AI summaries.",
        link="/whatsapp",
        category="test",
        is_read=False,
    )
    db.add(n)
    db.commit()
    push_sent = push_service.send_push_to_user(
        db,
        me.id,
        title=n.title,
        body=n.message,
        url="/whatsapp",
        tag="parshagent-test",
        category="test",
    )
    return {"ok": True, "push_sent": push_sent, "notification_id": n.id}


@router.post("/{nid}/read", response_model=NotificationOut)
def mark_read(nid: int, db: Session = Depends(get_db), me: User = Depends(get_current_user)):
    n = (db.query(Notification)
           .filter(Notification.id == nid, Notification.user_id == me.id).first())
    if not n:
        raise HTTPException(404, "Notification not found")
    n.is_read = True
    db.commit()
    db.refresh(n)
    return NotificationOut.model_validate(n)


@router.post("/read-all")
def mark_all_read(db: Session = Depends(get_db), me: User = Depends(get_current_user)):
    db.query(Notification).filter(Notification.user_id == me.id,
                                  ~Notification.is_read).update({"is_read": True})
    db.commit()
    return {"ok": True}
