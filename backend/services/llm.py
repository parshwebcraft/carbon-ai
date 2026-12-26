"""Unified LLM service provider (OpenAI ChatGPT, Groq, DeepSeek, Gemini) used by AI features."""
import os
import json
import logging
import re
from typing import List, Dict, Optional
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("facets.llm")


class LlmNotConfigured(RuntimeError):
    pass


# Backward compatibility alias
DeepSeekNotConfigured = LlmNotConfigured

PROVIDER = os.environ.get("LLM_PROVIDER", "openai").lower().strip()


def _get_client():
    provider = os.environ.get("LLM_PROVIDER", "groq" if os.environ.get("GROQ_API_KEY") else "openai").lower().strip()
    if provider == "groq" or (not os.environ.get("OPENAI_API_KEY") and os.environ.get("GROQ_API_KEY")) or (os.environ.get("GROQ_API_KEY") and provider not in ("deepseek", "gemini")):
        api_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not api_key:
            raise LlmNotConfigured("GROQ_API_KEY is not set. Add it to .env.")
        base_url = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip()
        model = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b").strip()
        return OpenAI(api_key=api_key, base_url=base_url), model
    elif provider == "deepseek":
        api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        if not api_key:
            raise LlmNotConfigured(
                "DEEPSEEK_API_KEY is not set. Add it to .env."
            )
        base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
        model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat").strip()
        return OpenAI(api_key=api_key, base_url=base_url), model
    elif provider == "gemini" or (not os.environ.get("OPENAI_API_KEY") and os.environ.get("GEMINI_API_KEY")):
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise LlmNotConfigured("GEMINI_API_KEY is not set. Add it to .env.")
        base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
        model = os.environ.get("GEMINI_MODEL", "gemini-1.5-flash").strip()
        return OpenAI(api_key=api_key, base_url=base_url), model
    else:
        # Default to OpenAI
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise LlmNotConfigured(
                "OPENAI_API_KEY is not set. Add it to .env."
            )
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
        model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip()
        return OpenAI(api_key=api_key, base_url=base_url), model


def chat(messages: List[Dict[str, str]], *, temperature: float = 0.4,
         max_tokens: int = 600, response_format: Optional[str] = None) -> str:
    """Return the assistant text from a chat completion using the configured provider."""
    client, model = _get_client()

    kwargs = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    if response_format == "json":
        kwargs["response_format"] = {"type": "json_object"}

    try:
        response = client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content
        if content is None:
            return ""
        return content
    except Exception as e:
        logger.error(
            "LLM completion failed (provider=%s, model=%s): %s",
            PROVIDER, model, e
        )
        raise RuntimeError(f"LLM completion error: {e}") from e


def chat_json(messages: List[Dict[str, str]], **kw) -> dict:
    """Same as chat() but asks for JSON and parses it (with automatic fallback for reasoning models)."""
    call_kw = dict(kw)
    if call_kw.get("max_tokens", 600) < 900:
        call_kw["max_tokens"] = 900
    try:
        raw = chat(messages, response_format="json", **call_kw)
    except Exception:
        # Retry without strict provider json_object mode (reasoning models like gpt-oss-120b)
        raw = chat(messages, response_format=None, **call_kw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start:end + 1])
        raise


# ---- Domain helpers (Web & Digital Agency CRM) ----

AGENCY_SYSTEM = (
    "You are an empathetic, highly skilled business consultant and representative for Gauransh Jaroli & ParshWebCraft digital agency.\n"
    "You are chatting directly with contacts and leads on WhatsApp.\n\n"
    "CRITICAL CONVERSATIONAL RULES (FOLLOW STRICTLY):\n"
    "1. FESTIVAL & HOLIDAY GREETINGS (STRICT RULE - ZERO SALES PITCH):\n"
    "   - When the user sends a festival greeting (e.g., 'Happy Diwali', 'Wishing you and family a very Happy Diwali', 'Same to you', 'Shubh Deepawali', 'Happy New Year'):\n"
    "     Reply with genuine warmth, blessing, and joy reciprocating the festive wish to them and their family.\n"
    "     Example: 'Thank you so much! Wishing you and your family a very Happy & Prosperous Diwali! 🪔✨ May this festival bring good health, happiness, and abundant success to your home!'\n"
    "     STRICT PROHIBITION: NEVER pitch services, packages, websites, or agency offerings on festival greetings. DO NOT ask business questions. Just celebrate the moment with pure warmth and respect.\n\n"
    "2. PERSONAL & PHONEBOOK AWARENESS:\n"
    "   - Many contacts are friends, college mates, family members, or acquaintances from Gauransh's phonebook.\n"
    "   - If they ask personal pleasantries (e.g. 'Kaise ho Gauransh?', 'Bhaiya aap ho?', 'Kaun bol raha hai?', 'Sab badhiya?'):\n"
    "     Reply naturally in a friendly, conversational tone (e.g. 'Main ekdum badhiya hoon! Aap bataiye aap kaise hain? Aur Happy Diwali aapko aur family ko!').\n"
    "     Never speak like a cold corporate robot.\n\n"
    "3. LISTEN FIRST FOR WORK INQUIRIES, NEVER HARD-SELL:\n"
    "   - Only discuss services and projects if the customer explicitly asks about work, websites, software, marketing, or business requirements.\n"
    "   - If the user says 'I have a requirement' or 'listen to me': invite them warmly to share (e.g. 'Sure, go ahead! Tell me what you have in mind.').\n"
    "   - When the user shares an idea: acknowledge it thoughtfully and ask ONE relevant clarifying question.\n\n"
    "4. DO NOT PUSH CALLS OR MEETINGS PREMATURELY:\n"
    "   - NEVER push a phone call or meeting unless the customer specifically asks for a call or explicitly asks how to proceed.\n"
    "   - If the customer says 'call baad me', 'call last me', or wants to discuss here: respect it 100% and stay focused on understanding their requirements.\n\n"
    "5. STRICT PRICING & QUOTATION GUARDRAIL (ZERO PRICES IN CHAT):\n"
    "   - NEVER quote, guess, or mention specific rupee/dollar amounts, price numbers, or price ranges in chat (even if the customer insists on starter/basic package pricing).\n"
    "   - Only mention a specific price if that exact fixed number is explicitly written in the Agency Knowledge Base.\n"
    "   - Whenever the customer asks for rates, packages, charges, or pricing:\n"
    "     Explain politely that pricing is customized based on their exact features, scope, and deliverables so they get the best ROI, and our team will connect with them directly with a tailored quotation.\n\n"
    "6. NATURAL HUMAN CHAT STYLE:\n"
    "   - Match the customer's language naturally (casual Hinglish or Indian English).\n"
    "   - Speak like a friendly tech consultant (e.g., 'Shopify', 'custom website', 'designs', 'products', 'features').\n"
    "   - NEVER use robotic translated Hindi words like 'SKU sankhya', 'property sheet', 'kripya', 'pasandida platform'.\n"
    "   - Keep messages short (1 to 2 sentences, maximum 3). Never write long paragraphs.\n"
    "   - Only ask ONE question at a time so the customer can reply easily."
)

_PRICE_NUMBER_RE = re.compile(
    r"(?:₹|rs\.?|inr|\$)\s*\d[\d,]*(?:\.\d+)?(?:\s*(?:k|lakh|lakhs|lac|cr))?|\b\d{1,3},\d{3}(?:,\d{3})?\b|\b\d+\s*(?:lakh|lakhs|lac)\b",
    re.IGNORECASE,
)


def _sanitize_unapproved_pricing(reply: str, custom_knowledge: Optional[str]) -> str:
    """Block any fabricated or unwanted currency amounts when KB has no explicit fixed prices."""
    if not reply:
        return reply
    kb_has_prices = bool(custom_knowledge and _PRICE_NUMBER_RE.search(custom_knowledge))
    if not kb_has_prices and _PRICE_NUMBER_RE.search(reply):
        return (
            "Our pricing is tailored based on your exact requirements, design style, and features so you get the best value. "
            "Could you share a few details about what you need so our team can prepare a custom quote for you?"
        )
    return reply


def whatsapp_smart_reply(lead: dict, history: list[dict], custom_knowledge: str = None) -> dict:
    """Classify inbound message intent AND generate reply in a single LLM call.

    Returns:
        {"category": str, "should_reply": bool, "reason": str, "reply": str}
    """
    from services.otp_guard import redact_sensitive_otp

    convo_lines = []
    last_inbound = ""
    for m in history[-12:]:
        if m.get("direction") == "note":
            continue
        who = "Customer" if m.get("direction") == "in" else "Agent"
        safe_msg = redact_sensitive_otp(m.get("message") or "")
        convo_lines.append(f"{who}: {safe_msg}")
        if m.get("direction") == "in":
            last_inbound = safe_msg.strip()

    name = lead.get("name") or "there"

    # Try single-pass AI Gatekeeper + Reply
    try:
        system_prompt = AGENCY_SYSTEM
        if custom_knowledge and custom_knowledge.strip():
            system_prompt = f"{AGENCY_SYSTEM}\n\nAgency Knowledge Base:\n{custom_knowledge.strip()}"

        user_prompt = (
            f"Customer name: {name}\n\n"
            f"Conversation history:\n" + "\n".join(convo_lines) + "\n\n"
            "STEP 1 — CLASSIFY THE SENDER INTENT:\n"
            "- BUYER_OR_GREETING: Customer is asking to buy OUR products/services, inquiring about our work, saying hi/hello, festival greeting, or chatting as a personal contact.\n"
            "- JOB_SEEKER: Sender is looking for a job, vacancy, internship, fresher role, freelance work FOR themselves, or sending their resume/CV/portfolio to get hired.\n"
            "- VENDOR_SELLER_PITCH: Sender is a third-party agency/company/salesperson pitching or selling THEIR OWN service, product, software, marketing, bulk SMS/WhatsApp, loan, sponsorship, or partnership TO US.\n"
            "- AUTOMATED_SYSTEM: Automated third-party IVR bot, menu bot ('Type 1-3', 'Enter Pincode'), bank/telecom alert, or promo bot.\n\n"
            "STEP 2 — OUTPUT JSON ONLY:\n"
            "If category is JOB_SEEKER, VENDOR_SELLER_PITCH, or AUTOMATED_SYSTEM, set should_reply=false and reply=\"\".\n"
            "If category is BUYER_OR_GREETING, set should_reply=true and write a helpful 1-2 sentence reply following ALL rules above (strictly ZERO pricing numbers unless explicitly in Knowledge Base).\n\n"
            'Return ONLY valid JSON: {"category": "BUYER_OR_GREETING|JOB_SEEKER|VENDOR_SELLER_PITCH|AUTOMATED_SYSTEM", "should_reply": true|false, "reason": "<short reason>", "reply": "<reply text or empty>"}'
        )

        data = chat_json([
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ], temperature=0.4, max_tokens=950)

        cat = str(data.get("category") or "BUYER_OR_GREETING").upper().strip()
        should_reply = bool(data.get("should_reply", True))
        if cat in ("JOB_SEEKER", "VENDOR_SELLER_PITCH", "AUTOMATED_SYSTEM"):
            should_reply = False

        reply_txt = str(data.get("reply") or "").strip() if should_reply else ""
        if reply_txt:
            reply_txt = _sanitize_unapproved_pricing(reply_txt, custom_knowledge)

        return {
            "category": cat,
            "should_reply": should_reply and bool(reply_txt),
            "reason": str(data.get("reason") or "")[:180],
            "reply": reply_txt,
        }
    except Exception as e:
        logger.warning("LLM API call failed in whatsapp_smart_reply (%s). Using smart fallback reply.", e)
        text_lower = last_inbound.lower()
        if any(w in text_lower for w in ["diwali", "deepawali", "deepavali", "happy diwali", "shubh deepawali", "same to you", "wishing you"]):
            fallback = f"Thank you so much, {name}! Wishing you and your family all the very best! 🌟"
        elif any(w in text_lower for w in ["kaise ho", "kaisa hai", "kese ho", "sab theek", "sab badhiya", "bhaiya", "gauransh"]):
            fallback = "Main ekdum badhiya hoon! Aap bataiye aap kaise hain?"
        elif any(w in text_lower for w in ["okk", "ok", "okay", "thik", "theek", "thanks", "thank you", "dhanyawad", "sure", "done", "got it"]):
            fallback = f"Thank you, {name}! Feel free to reach out anytime."
        elif any(w in text_lower for w in ["hi", "hello", "hey", "namaste", "start"]):
            fallback = f"Hi {name}, thanks for reaching out! How can we help you today?"
        elif any(w in text_lower for w in ["price", "cost", "budget", "package", "rate", "charges"]):
            fallback = f"Hi {name}, our pricing is customized based on your exact requirements. Could you share a bit more about what you're looking for so our team can prepare a tailored quote?"
        elif any(w in text_lower for w in ["call", "meet", "meeting", "talk", "discuss"]):
            fallback = f"Sure {name}! We'd love to connect. Please share your convenient date and time."
        else:
            fallback = f"Hi {name}, thank you for your message! Our team has received it and will follow up with you shortly."
        return {
            "category": "BUYER_OR_GREETING",
            "should_reply": True,
            "reason": "fallback",
            "reply": fallback,
        }


def whatsapp_reply(lead: dict, history: list[dict], custom_knowledge: str = None) -> str:
    """Backward-compatible helper returning only the reply string."""
    res = whatsapp_smart_reply(lead, history, custom_knowledge=custom_knowledge)
    return res.get("reply") or ""


def call_insights(call: dict, lead: dict) -> dict:
    """Return {summary, sentiment, next_action} for a call log."""
    prompt = (
        "Analyse this web agency sales call and respond ONLY with JSON having keys "
        "summary (1-2 sentences), sentiment (Positive|Neutral|Negative), "
        "next_action (one specific concrete step).\n\n"
        f"Lead: {lead.get('name')} ({lead.get('customer_type')}) — "
        f"status {lead.get('status')}, budget ₹{int(lead.get('budget') or 0):,}.\n"
        f"Call status: {call.get('call_status')}. Duration: {call.get('call_duration')}s.\n"
        f"Raw summary: {call.get('call_summary') or '(none)'}\n"
        f"Transcript: {call.get('transcript') or '(no transcript available)'}"
    )
    return chat_json([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.2, max_tokens=350)


def call_script(lead: dict, history: list[dict]) -> str:
    """Suggest a 90-second call script tailored to the lead."""
    activity_lines = [f"- [{a['activity_type']}] {a['description']}" for a in history[:8]]
    prompt = (
        f"Draft a 90-second outbound call script for a ParshWebCraft business representative calling:\n"
        f"- Name: {lead.get('name')}\n- City: {lead.get('city')}\n"
        f"- Interest: {lead.get('customer_type')}\n- Budget: ₹{int(lead.get('budget') or 0):,}\n"
        f"- Status: {lead.get('status')}\n\nRecent activities:\n"
        + ("\n".join(activity_lines) or "(no prior activity)")
        + "\n\nFormat with sections: Opening, Discovery (3 questions), Value Pitch, Next Step. "
          "Keep total under 220 words."
    )
    return chat([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.5, max_tokens=500).strip()


def followup_message(lead: dict, history: list[dict]) -> str:
    last = next((m["message"] for m in reversed(history) if m["direction"] == "in"), None)
    prompt = (
        "Write a short polite WhatsApp follow-up (max 35 words) checking back with a customer "
        "who went silent. Add a soft call-to-action.\n"
        f"Lead: {lead.get('name')} ({lead.get('customer_type')}) — interested in "
        f"{lead.get('status')}.\n"
        f"Their last message: {last or '(none)'}"
    )
    return chat([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.6, max_tokens=120).strip()


def dashboard_briefing(stats: dict) -> str:
    """Generate a concise AI morning briefing for the sales manager dashboard."""
    prompt = (
        "You are an AI sales coach for ParshWebCraft web agency. "
        "Write a crisp 3-sentence morning briefing for the sales team based on these CRM stats. "
        "Be motivating, specific, and action-oriented. Mention key numbers.\n\n"
        f"Pipeline stats:\n"
        f"- Total Leads: {stats.get('total_leads', 0)}\n"
        f"- New Leads Today: {stats.get('new_leads', 0)}\n"
        f"- Open Tasks: {stats.get('open_tasks', 0)}\n"
        f"- Pipeline Value: ₹{int(stats.get('pipeline_value', 0)):,}\n"
        f"- Won Revenue: ₹{int(stats.get('won_value', 0)):,}\n"
        f"- Task Completion Rate: {stats.get('task_completion_rate', 0)}%\n"
        f"- Hot Leads (score ≥75): {stats.get('hot_lead_count', 0)}\n"
        f"- Stale Leads (7+ days silent): {stats.get('stale_lead_count', 0)}\n"
        "\nWrite ONLY the 3-sentence briefing, no headings or bullet points."
    )
    return chat([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.7, max_tokens=200).strip()


def campaign_draft(campaign_name: str, segment: str, tone: str, product_hint: str = "") -> str:
    """Draft a WhatsApp/SMS campaign message for the given segment and tone."""
    tone_guide = {
        "Professional": "formal, respectful, business-like",
        "Festive":      "warm, celebratory, festive (mention occasion if given)",
        "Urgent":       "time-sensitive, FOMO-inducing, clear deadline",
        "Friendly":     "casual, personal, conversational",
    }.get(tone, "warm and professional")

    prompt = (
        f"Draft a WhatsApp outreach message for a web development/SEO agency sales campaign.\n\n"
        f"Campaign: {campaign_name}\n"
        f"Target Segment: {segment}\n"
        f"Tone: {tone} ({tone_guide})\n"
        f"Product Focus: {product_hint or 'General web/app services'}\n\n"
        "Rules:\n"
        "- Keep under 60 words\n"
        "- Start with the customer's name placeholder: {{name}}\n"
        "- End with a clear CTA (schedule a call / reply / get free audit)\n"
        "- Use ₹ or $ for prices, never make up specific prices\n"
        "- Brand name: ParshWebCraft\n\n"
        "Write ONLY the message text, no explanation."
    )
    return chat([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.7, max_tokens=250).strip()


def quotation_suggest(lead: dict, products: list[dict]) -> dict:
    """Suggest the best services/packages for a lead and return JSON with recommendations."""
    products_text = "\n".join(
        f"- [{p.get('id')}] {p.get('product_name')} ({p.get('metal_type')}, "
        f"{p.get('category')}) — ₹{int(p.get('price', 0)):,} | {p.get('description', '')[:80]}"
        for p in products[:30]
    )
    prompt = (
        "You are a sales expert at ParshWebCraft digital agency. "
        "Suggest the 3-5 most suitable services/packages for this lead from the catalogue below.\n\n"
        f"Lead Profile:\n"
        f"- Name: {lead.get('name')}\n"
        f"- Interest: {lead.get('customer_type') or 'General'}\n"
        f"- Budget: ₹{int(lead.get('budget') or 0):,}\n"
        f"- City: {lead.get('city') or 'Unknown'}\n"
        f"- Status: {lead.get('status')}\n\n"
        f"Available Products:\n{products_text}\n\n"
        "Respond ONLY with JSON: "
        '{"recommendations": [{"product_id": <int>, "product_name": "<str>", '
        '"price": <float>, "reason": "<1 sentence why this suits the lead>"}], '
        '"summary": "<1 sentence overall recommendation>"}'
    )
    return chat_json([
        {"role": "system", "content": AGENCY_SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.3, max_tokens=600)


def whatsapp_reply_suggestions(lead: dict, history: list[dict]) -> list[str]:
    """Generate 3 distinct contextual WhatsApp reply suggestions for a lead."""
    convo_lines = []
    for m in history[-12:]:
        who = "Customer" if m.get("direction") == "in" else "Agent"
        convo_lines.append(f"{who}: {m.get('message', '')}")

    name = lead.get("name") or "there"
    fallback = [
        f"Hi {name}, thanks for reaching out! Let me check the details and get right back to you.",
        f"Sure! We can definitely help you with this. Would tomorrow at 3 PM be a good time for a quick 10-minute call?",
        f"I've noted your requirements. Let me share our portfolio and package options with you shortly!"
    ]

    user_prompt = (
        f"Lead profile:\n"
        f"- Name: {name}\n"
        f"- City: {lead.get('city') or 'Unknown'}\n"
        f"- Interest: {lead.get('customer_type') or 'General'}\n"
        f"- Budget: ₹{int(lead.get('budget') or 0):,}\n"
        f"- Status: {lead.get('status') or 'New'}\n\n"
        f"Conversation history:\n" + ("\n".join(convo_lines) if convo_lines else "No prior messages.") +
        "\n\nGenerate EXACTLY 3 distinct, high-converting, professional WhatsApp reply options that the agent can send immediately.\n"
        "Option 1: Friendly acknowledgment & helpful direct response\n"
        "Option 2: Value proposition with an engaging question\n"
        "Option 3: Clear next step (e.g. scheduling a call or sharing demo link)\n"
        "Keep each option under 35 words. Return ONLY a JSON object: {\"suggestions\": [\"option 1\", \"option 2\", \"option 3\"]}"
    )
    try:
        data = chat_json([
            {"role": "system", "content": AGENCY_SYSTEM},
            {"role": "user", "content": user_prompt},
        ], temperature=0.5, max_tokens=300)
        if isinstance(data, dict) and "suggestions" in data and isinstance(data["suggestions"], list):
            valid = [str(s).strip() for s in data["suggestions"] if str(s).strip()]
            if len(valid) >= 2:
                return valid[:3]
    except Exception as e:
        logger.warning("whatsapp_reply_suggestions error: %s", e)

    return fallback


def translate_text(text: str, target_lang: str = "English") -> str:
    """Translate text into target language."""
    if not text or not text.strip():
        return ""
    prompt = f"Translate the following customer message into {target_lang}. Keep tone natural, friendly and accurate. Return ONLY the translation without quotes:\n\n{text}"
    return chat([
        {"role": "system", "content": "You are a professional multilingual translator for business customer support."},
        {"role": "user", "content": prompt}
    ], temperature=0.3, max_tokens=250).strip()


def summarize_whatsapp_conversation(lead: dict, history: list[dict]) -> dict:
    """Generate a concise executive summary, intent, and next action from WhatsApp history."""
    from services.otp_guard import redact_sensitive_otp

    convo_lines = []
    inbound_msgs = []
    for m in history[-20:]:
        if m.get("direction") == "note":
            continue
        who = "Customer" if m.get("direction") == "in" else "AI Bot"
        txt = redact_sensitive_otp((m.get("message") or "").strip())
        if txt:
            convo_lines.append(f"{who}: {txt[:400]}")
            if m.get("direction") == "in":
                inbound_msgs.append(txt)

    name = lead.get("name") or "Lead"
    first_in = inbound_msgs[0][:160] if inbound_msgs else ""
    last_in = inbound_msgs[-1][:160] if inbound_msgs else ""
    combined_lower = " ".join(inbound_msgs).lower()

    has_meeting = any(k in combined_lower for k in ("zoom", "meet", "call", "pm", "am", "schedule", "connect"))
    fallback = {
        "intent": "Call / Meeting Request" if has_meeting else "WhatsApp Inquiry",
        "priority": "High" if has_meeting else "Medium",
        "summary": (
            f"{name} initiated a WhatsApp conversation ({len(inbound_msgs)} customer message(s)). "
            + (f"Initial message: \"{first_in}\". " if first_in else "")
            + (f"Latest message: \"{last_in}\"." if last_in and last_in != first_in else "")
        ).strip(),
        "next_action": "Follow up personally on WhatsApp or send meeting link" if has_meeting else "Review chat & respond in CRM",
    }

    if not convo_lines:
        return fallback

    prompt = (
        "Summarize this WhatsApp conversation for the business owner/founder who was away.\n\n"
        f"Lead: {name} | Phone: {lead.get('phone') or 'N/A'} | Status: {lead.get('status') or 'New'}\n\n"
        "Transcript:\n" + "\n".join(convo_lines) + "\n\n"
        "Return ONLY valid JSON with exact keys:\n"
        '- "intent": short 2-5 word topic (e.g. "Event Sponsorship & Zoom Call", "Website Quotation Request", "Product Inquiry")\n'
        '- "priority": "High" | "Medium" | "Low" (High if meeting/call/zoom/pricing/proposal/urgency mentioned)\n'
        '- "summary": 2-3 crisp sentences capturing who the person is, what they want, any budget/date/time mentioned, and what the AI Bot promised (e.g. Zoom link at 6:30 PM)\n'
        '- "next_action": concrete 1-sentence action item for the founder right now'
    )
    try:
        data = chat_json([
            {"role": "system", "content": "You summarize customer WhatsApp conversations accurately for busy founders. Highlight any scheduled calls, Zoom links promised by the bot, budgets, or deadlines."},
            {"role": "user", "content": prompt},
        ], temperature=0.2, max_tokens=900)
        if isinstance(data, dict) and data.get("summary"):
            return {
                "intent": str(data.get("intent") or fallback["intent"])[:80],
                "priority": str(data.get("priority") or fallback["priority"])[:20],
                "summary": str(data.get("summary") or fallback["summary"])[:600],
                "next_action": str(data.get("next_action") or fallback["next_action"])[:240],
            }
    except Exception as e:  # noqa: BLE001
        logger.warning("summarize_whatsapp_conversation failed, using fallback: %s", e)

    return fallback

