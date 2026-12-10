"""Rate limits for the Telegram login endpoints, keyed on the caller's address.

Keyed on the address even for signed-in callers (linking), so a session
cannot be used to dodge the limit.
"""

from rest_framework.throttling import SimpleRateThrottle


class _ByAddress(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class TelegramStartThrottle(_ByAddress):
    """Each start writes a row and arms a deep link."""

    scope = "telegram_start"
    rate = "10/min"


class TelegramStatusThrottle(_ByAddress):
    """The SPA polls every two seconds; leave room for a second tab."""

    scope = "telegram_status"
    rate = "90/min"


class TelegramPhoneThrottle(_ByAddress):
    """Phone login pushes a Telegram message; keep it rare per address."""

    scope = "telegram_phone"
    rate = "5/min"
