"""Instant Dual Alerts Service for ParshAgent.

Dispatches instant concurrent notifications to the business owner/founder across:
1. WhatsApp Alert (Meta Cloud API to personal phone)
2. Email Alert (Rich HTML email via SMTP)
3. In-App CRM Notification (bell icon + lead activity timeline)

Triggered on:
- Discovery Call Booked / Requested
- Quotation / Proposal Requested
- Human Agent Handover Requested
- Coaching Demo Class Scheduled (Voice / WhatsApp)
- High-Intent Lead Qualified
"""
from __future__ import annotations

import html
import json
import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional, Dict, Any
from datetime import datetime, timezone

from sqlalchemy.orm import Session
import httpx
from models import AiAgentConfig, Company, User, Notification, Activity, Lead
from services import whatsapp_cloud, push_service

logger = logging.getLogger("facets.alerts")


def _get_owner_contact(db: Session, company_id: Optional[str] = None) -> tuple[str, str]:
    """Retrieve owner phone and email for a company."""
    phone = ""
    email = ""

    # 1. Check AiAgentConfig
    if company_id:
        cfg = db.query(AiAgentConfig).filter(AiAgentConfig.company_id == company_id).first()
        if cfg:
            phone = (cfg.founder_phone or "").strip()
            email = (cfg.founder_email or "").strip()

    # 2. Check Admin User
    if not email or not phone:
        q = db.query(User)
        if company_id:
            q = q.filter(User.company_id == company_id)
        admin = q.filter(User.role.in_(["Admin", "SuperAdmin"])).first() or q.first()
        if admin:
            if not email and admin.email:
                email = admin.email.strip()
            if not phone and admin.phone:
                phone = admin.phone.strip()

    # 3. Defaults & Fallbacks
    if not phone:
        phone = os.environ.get("FOUNDER_PHONE", "918442097839").strip()
    if not email:
        email = os.environ.get("ALERT_FALLBACK_EMAIL", "admin@parshwebcraft.in").strip()

    return phone, email


def are_auto_alerts_paused(db: Optional[Session] = None) -> bool:
    """Return True if automated emails, founder WhatsApp alerts, and push storms are paused."""
    env_flag = os.environ.get("AUTO_ALERTS_PAUSED", "").strip().lower()
    if env_flag in ("true", "1", "yes"):
        return True

    close_db = False
    if db is None:
        try:
            from database import SessionLocal
            db = SessionLocal()
            close_db = True
        except Exception:
            return False

    try:
        from models import Setting
        row = db.query(Setting).filter(Setting.key == "auto_alerts_paused").first()
        if row and row.value:
            data = json.loads(row.value)
            return bool(data.get("paused", False))
    except Exception:
        pass
    finally:
        if close_db and db is not None:
            db.close()
    return False


def set_auto_alerts_paused(paused: bool, db: Optional[Session] = None) -> bool:
    """Persist global auto-alerts pause state in Setting table."""
    close_db = False
    if db is None:
        from database import SessionLocal
        db = SessionLocal()
        close_db = True
    try:
        from models import Setting
        row = db.query(Setting).filter(Setting.key == "auto_alerts_paused").first()
        val = json.dumps({"paused": bool(paused)})
        if row:
            row.value = val
        else:
            db.add(Setting(key="auto_alerts_paused", value=val))
        db.commit()
        return bool(paused)
    finally:
        if close_db and db is not None:
            db.close()


def send_whatsapp_alert(
    *,
    to_phone: str,
    message: str,
    company_id: Optional[str] = None,
    db: Optional[Session] = None,
) -> bool:
    """Send formatted alert text to owner WhatsApp number."""
    if not to_phone or not message:
        return False

    if are_auto_alerts_paused(db):
        logger.info("Auto alerts paused — skipping founder WhatsApp alert to %s", to_phone)
        return False

    clean_phone = whatsapp_cloud._normalize(to_phone)
    if not clean_phone:
        logger.warning("Invalid alert phone number: %s", to_phone)
        return False

    try:
        if whatsapp_cloud.is_configured():
            whatsapp_cloud.send_text(clean_phone, message, company_id=company_id)
            logger.info("Owner WhatsApp alert delivered to %s", clean_phone)
            return True
        else:
            logger.warning("WhatsApp Cloud not configured for company %s", company_id)
    except Exception as e:
        logger.error("Failed to deliver WhatsApp alert to %s: %s", clean_phone, e)
    return False


def _send_via_resend(
    *,
    api_key: str,
    from_email: str,
    to_email: str,
    subject: str,
    html_content: str,
    text_content: Optional[str] = None,
    reply_to: Optional[str] = None,
) -> bool:
    """Dispatch email via Resend REST API (https://api.resend.com/emails)."""
    if not api_key or not to_email:
        return False
    payload: Dict[str, Any] = {
        "from": from_email,
        "to": [to_email],
        "subject": subject,
        "html": html_content,
    }
    if text_content:
        payload["text"] = text_content
    if reply_to:
        payload["reply_to"] = reply_to
    try:
        with httpx.Client(timeout=12.0) as client:
            r = client.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if 200 <= r.status_code < 300:
            logger.info("Resend email delivered to %s (id=%s)", to_email, r.json().get("id"))
            return True
        logger.warning("Resend API error %s for %s: %s", r.status_code, to_email, r.text[:250])
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning("Resend HTTP call failed for %s: %s", to_email, e)
        return False


def send_email_alert(
    *,
    to_email: str,
    subject: str,
    html_content: str,
    text_content: Optional[str] = None,
    db: Optional[Session] = None,
    company_id: Optional[str] = None,
) -> bool:
    """Send rich HTML email alert via Company Custom SMTP/Resend, or Master Resend API, or Global SMTP."""
    if not to_email or not subject or not html_content:
        return False

    if are_auto_alerts_paused(db):
        logger.info("Auto alerts paused — skipping email alert to %s (%s)", to_email, subject[:60])
        return False

    # 1. Check company-specific custom Integrations (SMTP or Resend BYOK)
    custom_smtp_cfg = None
    custom_resend_key = ""
    custom_resend_from = ""
    if db and company_id:
        try:
            from models import Integration
            smtp_int = db.query(Integration).filter(
                Integration.app_name == "smtp",
                Integration.company_id == company_id,
                Integration.enabled == True,
            ).first()
            if smtp_int and smtp_int.api_key:
                custom_smtp_cfg = json.loads(smtp_int.api_key)

            resend_int = db.query(Integration).filter(
                Integration.app_name == "resend",
                Integration.company_id == company_id,
                Integration.enabled == True,
            ).first()
            if resend_int and resend_int.api_key:
                custom_resend_key = resend_int.api_key.strip()
                custom_resend_from = (resend_int.secret_key or "").strip()
        except Exception as e:
            logger.debug("Could not read company email integration config: %s", e)

    # 1A. Company Custom Resend Key
    if custom_resend_key:
        from_addr = custom_resend_from or os.environ.get("RESEND_FROM_EMAIL", "ParshAgent Alerts <alerts@parshwebcraft.in>").strip()
        if _send_via_resend(
            api_key=custom_resend_key,
            from_email=from_addr,
            to_email=to_email,
            subject=subject,
            html_content=html_content,
            text_content=text_content,
        ):
            return True

    # 1B. Company Custom SMTP
    if custom_smtp_cfg and custom_smtp_cfg.get("username") and custom_smtp_cfg.get("password"):
        host = custom_smtp_cfg.get("host", "smtp.gmail.com")
        port = int(custom_smtp_cfg.get("port", 587))
        username = custom_smtp_cfg.get("username", "")
        password = custom_smtp_cfg.get("password", "")
        sender = custom_smtp_cfg.get("sender") or username
        try:
            msg = MIMEMultipart("alternative")
            msg["From"] = sender
            msg["To"] = to_email
            msg["Subject"] = subject
            plain_text = text_content or html_content.replace("<br/>", "\n").replace("<br>", "\n")
            msg.attach(MIMEText(plain_text, "plain"))
            msg.attach(MIMEText(html_content, "html"))
            server = smtplib.SMTP(host, port, timeout=12)
            server.starttls()
            server.login(username, password)
            server.sendmail(sender, [to_email], msg.as_string())
            server.quit()
            logger.info("Owner email alert sent via custom SMTP to %s", to_email)
            return True
        except Exception as e:
            logger.warning("Custom SMTP email delivery to %s failed: %s", to_email, e)

    # 2. Platform Master Resend API Key (.env) — handles all system alerts cleanly for every tenant
    master_resend_key = os.environ.get("RESEND_API_KEY", "").strip()
    if master_resend_key:
        master_from = os.environ.get("RESEND_FROM_EMAIL", "ParshAgent Alerts <alerts@parshwebcraft.in>").strip()
        if _send_via_resend(
            api_key=master_resend_key,
            from_email=master_from,
            to_email=to_email,
            subject=subject,
            html_content=html_content,
            text_content=text_content,
        ):
            return True

    # 3. Fallback: Global SMTP (.env)
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    username = os.environ.get("SMTP_USER", "")
    password = os.environ.get("SMTP_PASS", "")
    sender = os.environ.get("SMTP_FROM", username or "alerts@parshagent.com")

    if not username or not password:
        logger.info("Neither Resend nor SMTP configured — skipping email delivery to %s", to_email)
        return False

    try:
        msg = MIMEMultipart("alternative")
        msg["From"] = sender
        msg["To"] = to_email
        msg["Subject"] = subject

        plain_text = text_content or html_content.replace("<br/>", "\n").replace("<br>", "\n")
        msg.attach(MIMEText(plain_text, "plain"))
        msg.attach(MIMEText(html_content, "html"))

        server = smtplib.SMTP(host, port, timeout=12)
        server.starttls()
        server.login(username, password)
        server.sendmail(sender, [to_email], msg.as_string())
        server.quit()
        logger.info("Owner email alert sent to %s", to_email)
        return True
    except Exception as e:
        logger.warning("SMTP email delivery to %s failed: %s", to_email, e)
        return False


def dispatch_notification_and_push(
    *,
    db: Session,
    company_id: Optional[str],
    title: str,
    message: str,
    link: str = "/whatsapp",
    category: str = "whatsapp",
    tag: Optional[str] = None,
) -> int:
    """Create In-App Notification rows AND immediately fire Web Push to mobile PWA & browsers."""
    created = 0
    try:
        q = db.query(User).filter(User.is_active == True)
        if company_id:
            q = q.filter(User.company_id == company_id)
        users = q.all()
        if not users and company_id:
            users = db.query(User).filter(User.is_active == True).all()

        for u in users:
            db.add(Notification(
                user_id=u.id,
                title=title[:200],
                message=message,
                link=link,
                category=category,
                is_read=False,
            ))
            created += 1
        db.commit()
    except Exception as e:
        logger.warning("Could not persist notification rows: %s", e)
        db.rollback()

    if not are_auto_alerts_paused(db):
        try:
            push_service.send_push_to_company(
                db,
                company_id,
                title=title,
                body=message,
                url=link,
                tag=tag,
                category=category,
            )
        except Exception as e:
            logger.warning("Web push dispatch failed: %s", e)
    else:
        logger.info("Auto alerts paused — suppressed Web Push for '%s'", title)

    return created


def dispatch_dual_alert(
    *,
    event_type: str,
    lead: Lead,
    details: Dict[str, Any],
    db: Session,
    company_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Central orchestrator for Instant Dual Alerts (WhatsApp + Email + In-App + Web Push)."""
    cid = company_id or lead.company_id
    owner_phone, owner_email = _get_owner_contact(db, cid)

    # 1. Compose headline and metadata based on event type
    headline_map = {
        "discovery_call": "📅 New Discovery Call / Meeting Requested!",
        "proposal_requested": "📑 Quotation / Proposal Requested!",
        "demo_scheduled": "🎓 7-Day Demo Class Scheduled!",
        "handover_requested": "🚨 Customer Requested Human Agent!",
        "lead_qualified": "⭐ High-Intent Lead Qualified!",
    }
    headline = headline_map.get(event_type, f"⚡ New Lead Alert: {event_type.replace('_', ' ').title()}")

    client_name = lead.name or "Prospective Client"
    client_phone = lead.phone or "Not provided"
    company_name = details.get("company") or lead.company or details.get("school") or "N/A"
    requirement = details.get("requirement") or lead.customer_type or "General Inquiry"
    budget = f"₹{lead.budget:,.0f}" if lead.budget else (details.get("budget") or "Discuss on call")
    slot = details.get("slot") or details.get("appointment_date") or "Immediate Callback Requested"
    notes = details.get("notes") or details.get("summary") or lead.notes or "Engaged via AI"
    chat_summary = details.get("chat_summary") or ""
    next_action = details.get("next_action") or ""
    wa_link = f"https://parshagent.com/whatsapp?lead={lead.id}"
    crm_link = f"https://parshagent.com/leads/{lead.id}"

    # 2. Channel 1: WhatsApp Alert Text
    summary_block_wa = f"\n🤖 *AI Summary:* {chat_summary[:260]}" if chat_summary else ""
    next_block_wa = f"\n✅ *Next Step:* {next_action[:140]}" if next_action else ""
    wa_alert = (
        f"🔥 *[ParshAgent Alert]* {headline}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 *Client:* {client_name}\n"
        f"📱 *Phone:* {client_phone}\n"
        f"🏢 *Company/School:* {company_name}\n"
        f"💼 *Interest:* {requirement}\n"
        f"💰 *Budget:* {budget}\n"
        f"📅 *Preferred Slot:* {slot}\n"
        f"💬 *Notes:* {notes[:160]}"
        f"{summary_block_wa}"
        f"{next_block_wa}\n"
        f"🔗 *Open Chat:* {wa_link}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ _ParshAgent Live Notification System_"
    )

    # Avoid notifying the lead themselves if lead phone matches owner phone
    wa_sent = False
    clean_lead = whatsapp_cloud._normalize(lead.phone)
    clean_owner = whatsapp_cloud._normalize(owner_phone)
    if clean_owner and clean_owner != clean_lead:
        wa_sent = send_whatsapp_alert(to_phone=owner_phone, message=wa_alert, company_id=cid)

    # 3. Channel 2: Rich HTML Email Alert
    summary_html = ""
    if chat_summary:
        summary_html = f"""
          <div class="notes-box" style="border-left-color: #10b981; background: #ecfdf5;">
            <strong>🤖 AI Chat Summary:</strong><br/>{html.escape(chat_summary)}
            {f'<br/><br/><strong>✅ Next Step:</strong> {html.escape(next_action)}' if next_action else ''}
          </div>
        """

    email_subject = f"🔥 {headline} — {client_name} ({client_phone})"
    email_html = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 24px; color: #1e293b; }}
        .card {{ max-width: 580px; margin: 0 auto; background: #ffffff; border-radius: 16px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
        .header {{ background: linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%); color: #ffffff; padding: 24px; }}
        .title {{ font-size: 20px; font-weight: 700; margin: 0 0 6px 0; }}
        .subtitle {{ font-size: 13px; opacity: 0.9; margin: 0; }}
        .content {{ padding: 24px; }}
        .info-row {{ display: flex; justify-content: space-between; padding: 10px 0; border-bottom: 1px solid #f1f5f9; font-size: 14px; }}
        .info-label {{ color: #64748b; font-weight: 500; }}
        .info-value {{ color: #0f172a; font-weight: 600; text-align: right; }}
        .notes-box {{ background: #f8fafc; border-left: 4px solid #4f46e5; padding: 12px 16px; border-radius: 6px; margin: 18px 0; font-size: 13px; color: #334155; }}
        .btn {{ display: inline-block; text-align: center; background: #4f46e5; color: #ffffff !important; text-decoration: none; padding: 12px 20px; border-radius: 8px; font-weight: 600; font-size: 14px; margin-top: 12px; margin-right: 8px; }}
        .btn-green {{ background: #059669; }}
        .footer {{ padding: 16px 24px; background: #f8fafc; border-top: 1px solid #f1f5f9; font-size: 11px; color: #94a3b8; text-align: center; }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="header">
          <h2 class="title">{html.escape(headline)}</h2>
          <p class="subtitle">ParshAgent Autonomous Sales AI • Real-Time Alert</p>
        </div>
        <div class="content">
          <div class="info-row"><span class="info-label">👤 Client Name</span><span class="info-value">{html.escape(client_name)}</span></div>
          <div class="info-row"><span class="info-label">📱 Phone</span><span class="info-value">{html.escape(client_phone)}</span></div>
          <div class="info-row"><span class="info-label">🏢 Company / Institute</span><span class="info-value">{html.escape(str(company_name))}</span></div>
          <div class="info-row"><span class="info-label">💼 Requirement</span><span class="info-value">{html.escape(str(requirement))}</span></div>
          <div class="info-row"><span class="info-label">💰 Approximate Budget</span><span class="info-value">{html.escape(str(budget))}</span></div>
          <div class="info-row"><span class="info-label">📅 Preferred Slot</span><span class="info-value">{html.escape(str(slot))}</span></div>

          <div class="notes-box">
            <strong>Notes:</strong> {html.escape(str(notes))}
          </div>
          {summary_html}

          <a href="{wa_link}" class="btn btn-green">💬 Open WhatsApp Chat</a>
          <a href="{crm_link}" class="btn">🚀 View Lead Profile</a>
        </div>
        <div class="footer">
          Delivered in real-time by ParshAgent Dual Alerts Engine • <a href="https://parshagent.com" style="color: #64748b;">parshagent.com</a>
        </div>
      </div>
    </body>
    </html>
    """
    email_sent = False
    if owner_email:
        email_sent = send_email_alert(
            to_email=owner_email,
            subject=email_subject,
            html_content=email_html,
            db=db,
            company_id=cid,
        )

    # 4. Channel 3 + 4: In-App Notification + Mobile/Browser Web Push
    push_msg = f"{client_name} ({client_phone}): {(chat_summary or notes)[:120]}"
    dispatch_notification_and_push(
        db=db,
        company_id=cid,
        title=headline,
        message=push_msg,
        link=f"/whatsapp?lead={lead.id}",
        category=event_type,
        tag=f"wa-alert-{lead.id}",
    )

    try:
        db.add(Activity(
            company_id=cid,
            lead_id=lead.id,
            activity_type="Alert",
            description=f"Instant Alerts dispatched ({'WhatsApp delivered' if wa_sent else 'WhatsApp skipped'}, {'Email delivered' if email_sent else 'Email skipped'}, Push notified)",
        ))
        db.commit()
    except Exception as e:
        logger.warning("Could not persist alert activity: %s", e)

    return {
        "ok": True,
        "whatsapp_sent": wa_sent,
        "email_sent": email_sent,
        "owner_phone": owner_phone,
        "owner_email": owner_email,
        "headline": headline,
    }


def dispatch_new_lead_alert(
    *,
    lead: Lead,
    db: Session,
    first_message: Optional[str] = None,
    channel: str = "WhatsApp",
) -> Dict[str, Any]:
    """Notify owner immediately via In-App, Web Push, Email, and WhatsApp when a brand-new lead arrives."""
    cid = lead.company_id
    owner_phone, owner_email = _get_owner_contact(db, cid)
    client_name = lead.name or "New Lead"
    client_phone = lead.phone or "No phone"
    preview = (first_message or lead.notes or f"New {channel} lead received").strip()

    title = f"🆕 New {channel} Lead: {client_name}"
    push_body = f"{client_phone} • {preview[:140]}"
    link = f"/whatsapp?lead={lead.id}" if channel.lower() == "whatsapp" else f"/leads/{lead.id}"

    dispatch_notification_and_push(
        db=db,
        company_id=cid,
        title=title,
        message=push_body,
        link=link,
        category="new_lead",
        tag=f"new-lead-{lead.id}",
    )

    email_sent = False
    if owner_email:
        crm_link = f"https://parshagent.com{link}"
        email_html = f"""
        <!DOCTYPE html>
        <html>
        <head><meta charset="utf-8"></head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background:#f8fafc; padding:24px; color:#1e293b;">
          <div style="max-width:580px; margin:0 auto; background:#ffffff; border-radius:16px; border:1px solid #e2e8f0; overflow:hidden;">
            <div style="background:linear-gradient(135deg,#059669,#10b981); color:#fff; padding:22px 24px;">
              <h2 style="margin:0 0 4px 0; font-size:20px;">🆕 New {html.escape(channel)} Lead Arrived!</h2>
              <p style="margin:0; font-size:13px; opacity:0.9;">ParshAgent Instant Lead Alert</p>
            </div>
            <div style="padding:24px;">
              <p style="margin:0 0 8px 0;"><strong>👤 Name:</strong> {html.escape(client_name)}</p>
              <p style="margin:0 0 8px 0;"><strong>📱 Phone:</strong> {html.escape(client_phone)}</p>
              <p style="margin:0 0 16px 0;"><strong>📍 Source:</strong> {html.escape(lead.source or channel)}</p>
              <div style="background:#f1f5f9; border-left:4px solid #10b981; padding:12px 16px; border-radius:6px; font-size:14px; color:#0f172a; margin-bottom:20px;">
                <strong>First Message / Note:</strong><br/>{html.escape(preview[:600])}
              </div>
              <a href="{crm_link}" style="display:inline-block; background:#4f46e5; color:#fff; text-decoration:none; padding:12px 22px; border-radius:8px; font-weight:600; font-size:14px;">
                💬 View Chat &amp; Lead in ParshAgent
              </a>
            </div>
          </div>
        </body>
        </html>
        """
        email_sent = send_email_alert(
            to_email=owner_email,
            subject=f"🆕 New {channel} Lead: {client_name} ({client_phone})",
            html_content=email_html,
            text_content=f"New {channel} Lead: {client_name} ({client_phone})\nMessage: {preview[:400]}\nOpen: {crm_link}",
            db=db,
            company_id=cid,
        )

    wa_sent = False
    clean_lead = whatsapp_cloud._normalize(lead.phone)
    clean_owner = whatsapp_cloud._normalize(owner_phone)
    if clean_owner and clean_owner != clean_lead:
        wa_msg = (
            f"🆕 *New {channel} Lead!*\n"
            f"👤 *Name:* {client_name}\n"
            f"📱 *Phone:* {client_phone}\n"
            f"💬 *Message:* {preview[:180]}\n"
            f"🔗 https://parshagent.com{link}"
        )
        wa_sent = send_whatsapp_alert(to_phone=owner_phone, message=wa_msg, company_id=cid)

    return {"ok": True, "email_sent": email_sent, "whatsapp_sent": wa_sent}


def dispatch_chat_summary_digest(
    *,
    lead: Lead,
    messages: list,
    summary_data: Dict[str, Any],
    db: Session,
) -> Dict[str, Any]:
    """Send rich AI Chat Summary digest (Email + In-App + Web Push) after AI finishes chatting."""
    cid = lead.company_id
    owner_phone, owner_email = _get_owner_contact(db, cid)
    client_name = lead.name or "Lead"
    client_phone = lead.phone or "N/A"
    intent = summary_data.get("intent") or "WhatsApp Conversation"
    priority = summary_data.get("priority") or "Medium"
    summary_text = summary_data.get("summary") or ""
    next_action = summary_data.get("next_action") or "Review chat in ParshAgent CRM"
    wa_link = f"https://parshagent.com/whatsapp?lead={lead.id}"

    # Build clean HTML transcript snippet (last 10 non-note messages)
    tx_rows = []
    for m in [x for x in messages if getattr(x, "direction", None) != "note"][-10:]:
        is_in = getattr(m, "direction", "") == "in"
        who = client_name if is_in else "AI Bot"
        bg = "#f1f5f9" if is_in else "#ecfdf5"
        color = "#0f172a" if is_in else "#065f46"
        msg_txt = html.escape((getattr(m, "message", "") or "")[:350]).replace("\n", "<br/>")
        tx_rows.append(
            f'<div style="background:{bg}; color:{color}; padding:8px 12px; border-radius:8px; margin-bottom:8px; font-size:13px;">'
            f'<strong>{html.escape(who)}:</strong> {msg_txt}</div>'
        )
    transcript_html = "".join(tx_rows)

    title = f"🤖 AI Chat Summary: {client_name} ({intent})"
    dispatch_notification_and_push(
        db=db,
        company_id=cid,
        title=title,
        message=f"{summary_text[:130]} | Next: {next_action[:70]}",
        link=f"/whatsapp?lead={lead.id}",
        category="summary",
        tag=f"wa-summary-{lead.id}",
    )

    email_sent = False
    if owner_email:
        prio_color = "#dc2626" if priority.lower() == "high" else ("#d97706" if priority.lower() == "medium" else "#2563eb")
        email_html = f"""
        <!DOCTYPE html>
        <html>
        <head><meta charset="utf-8"></head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background:#f8fafc; padding:24px; color:#1e293b;">
          <div style="max-width:620px; margin:0 auto; background:#ffffff; border-radius:16px; border:1px solid #e2e8f0; overflow:hidden;">
            <div style="background:linear-gradient(135deg,#4f46e5,#7c3aed); color:#fff; padding:22px 24px;">
              <span style="display:inline-block; background:{prio_color}; color:#fff; font-size:11px; font-weight:700; padding:3px 10px; border-radius:999px; text-transform:uppercase; margin-bottom:8px;">
                {html.escape(priority)} Priority • {html.escape(intent)}
              </span>
              <h2 style="margin:0 0 4px 0; font-size:20px;">📋 AI WhatsApp Chat Summary — {html.escape(client_name)}</h2>
              <p style="margin:0; font-size:13px; opacity:0.9;">{html.escape(client_phone)} • Status: {html.escape(lead.status or 'New')}</p>
            </div>
            <div style="padding:24px;">
              <div style="background:#eef2ff; border-left:4px solid #4f46e5; padding:14px 16px; border-radius:8px; margin-bottom:16px; font-size:14px; line-height:1.5;">
                <strong>🤖 Executive Summary:</strong><br/>{html.escape(summary_text)}
              </div>
              <div style="background:#ecfdf5; border-left:4px solid #10b981; padding:12px 16px; border-radius:8px; margin-bottom:20px; font-size:13px;">
                <strong>✅ Suggested Next Action:</strong> {html.escape(next_action)}
              </div>
              <h4 style="margin:0 0 10px 0; font-size:13px; color:#475569; text-transform:uppercase; letter-spacing:0.5px;">Recent Chat Transcript</h4>
              {transcript_html}
              <a href="{wa_link}" style="display:inline-block; background:#059669; color:#fff; text-decoration:none; padding:12px 22px; border-radius:8px; font-weight:600; font-size:14px; margin-top:12px;">
                💬 Reply to {html.escape(client_name)} in WhatsApp Inbox
              </a>
            </div>
          </div>
        </body>
        </html>
        """
        email_sent = send_email_alert(
            to_email=owner_email,
            subject=f"📋 AI Chat Summary [{priority}]: {client_name} — {intent}",
            html_content=email_html,
            text_content=f"AI Chat Summary for {client_name} ({client_phone})\nIntent: {intent}\nSummary: {summary_text}\nNext Action: {next_action}\nOpen: {wa_link}",
            db=db,
            company_id=cid,
        )

    return {"ok": True, "email_sent": email_sent, "summary": summary_text}


def bg_new_lead_alert(lead_id: int, first_message: Optional[str] = None, channel: str = "WhatsApp") -> None:
    """Background-safe wrapper for dispatch_new_lead_alert with its own DB session."""
    from database import SessionLocal
    db = SessionLocal()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead:
            dispatch_new_lead_alert(lead=lead, db=db, first_message=first_message, channel=channel)
    except Exception as e:  # noqa: BLE001
        logger.warning("bg_new_lead_alert failed for lead %s: %s", lead_id, e)
    finally:
        db.close()


def bg_dual_alert(
    event_type: str,
    lead_id: int,
    details: Optional[Dict[str, Any]] = None,
    include_summary: bool = True,
) -> None:
    """Background-safe wrapper for dispatch_dual_alert with optional live AI Chat Summary."""
    from database import SessionLocal
    from models import WhatsappMessage
    from services import llm

    db = SessionLocal()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return
        d = dict(details or {})
        if include_summary and not d.get("chat_summary"):
            msgs = (
                db.query(WhatsappMessage)
                .filter(WhatsappMessage.lead_id == lead.id)
                .order_by(WhatsappMessage.created_at.asc())
                .all()
            )
            if msgs:
                s = llm.summarize_whatsapp_conversation(
                    {"name": lead.name, "phone": lead.phone, "status": lead.status},
                    [{"direction": m.direction, "message": m.message} for m in msgs],
                )
                d["chat_summary"] = s.get("summary")
                d["next_action"] = s.get("next_action")
                if not d.get("requirement") and s.get("intent"):
                    d["requirement"] = s.get("intent")
                # Advance summary watermark so scheduler doesn't immediately re-send the same summary
                lead.last_summary_msg_id = msgs[-1].id
                lead.last_summary_sent_at = datetime.now(timezone.utc)
                db.commit()
        dispatch_dual_alert(
            event_type=event_type,
            lead=lead,
            details=d,
            db=db,
            company_id=lead.company_id,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("bg_dual_alert failed for lead %s: %s", lead_id, e)
    finally:
        db.close()


def bg_inbound_msg_push(lead_id: int, preview: str) -> None:
    """Background-safe In-App + Web Push notification for any incoming WhatsApp message."""
    from database import SessionLocal

    db = SessionLocal()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return
        name = lead.name or lead.phone or f"Lead #{lead.id}"
        dispatch_notification_and_push(
            db=db,
            company_id=lead.company_id,
            title=f"💬 {name}",
            message=(preview or "Sent a WhatsApp message")[:180],
            link=f"/whatsapp?lead={lead.id}",
            category="whatsapp",
            tag=f"wa-lead-{lead.id}",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("bg_inbound_msg_push failed for lead %s: %s", lead_id, e)
    finally:
        db.close()


def bg_quiet_shield_bell(
    lead_id: int,
    title: str,
    message: str,
    category: str = "shield",
) -> None:
    """Create a single quiet In-App Bell notification for Hiring/Vendor shielded messages (no email/push spam)."""
    from database import SessionLocal

    db = SessionLocal()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return
        q = db.query(User).filter(User.is_active == True)
        if lead.company_id:
            q = q.filter(User.company_id == lead.company_id)
        users = q.all() or db.query(User).filter(User.is_active == True).all()
        for u in users:
            db.add(Notification(
                user_id=u.id,
                title=title[:200],
                message=(message or "")[:240],
                link=f"/whatsapp?lead={lead.id}",
                category=category,
                is_read=False,
            ))
        db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("bg_quiet_shield_bell failed for lead %s: %s", lead_id, e)
    finally:
        db.close()
