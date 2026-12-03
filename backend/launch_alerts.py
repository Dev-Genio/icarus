import re

from .store import now, stamp

LOCAL_PART = re.compile(r"[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]{1,64}")
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
def signup_email(payload):
    value = payload.get("email") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value.isascii() or len(value) > 254:
        return None
    email = value.strip().lower()
    local, separator, domain = email.partition("@")
    labels = domain.split(".")
    if (not separator or not LOCAL_PART.fullmatch(local) or local.startswith(".") or local.endswith(".")
            or ".." in local or len(labels) < 2 or not all(DOMAIN_LABEL.fullmatch(label) for label in labels)):
        return None
    return email


def save_signup(db, email):
    db.execute("INSERT INTO launch_alert_signups (email, signed_up_at) VALUES (?, ?) ON CONFLICT DO NOTHING",
               (email, stamp(now())))
