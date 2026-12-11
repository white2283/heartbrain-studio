"""Desktop dynamic passphrases use the same three-minute window as the console."""
from datetime import datetime
import hmac
import unicodedata

from .reminders import CST


def normalized(value):
    return unicodedata.normalize("NFC", value.strip()) if isinstance(value, str) else ""


def dynamic(prefix, when):
    return normalized(prefix) + datetime.fromtimestamp(when, CST).strftime("%H%M")


def matches(prefix, password, when):
    candidate = normalized(password).encode("utf-8")
    # Evaluate every candidate before combining the matches.
    results = [hmac.compare_digest(candidate, dynamic(prefix, when + delta * 60).encode("utf-8"))
               for delta in (-1, 0, 1)]
    return any(results)
