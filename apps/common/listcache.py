"""Per-process memo for the big public content lists.

Building the writing list (about a thousand tasks) or the speaking list costs
hundreds of milliseconds of Python on a one-vCPU droplet, yet the content only
changes when staff edit it. Each list is kept in the worker's memory together
with a fingerprint: the row count and newest ``updated_at`` of every queryset
that feeds it. The fingerprint is re-read on every request (a couple of indexed
aggregates, about a millisecond), so a publish, edit or unpublish shows up on
the next request. ``TTL`` is only a backstop for edits that bypass
``updated_at`` (queryset ``.update()`` on child rows); clients already cache
these lists for five minutes, so a minute of server-side staleness is within
the existing contract.

Memory: one copy of each list per gunicorn worker, well under a megabyte each.
"""

import threading
import time

from django.db.models import Count, Max

TTL_SECONDS = 60

_store: dict[str, tuple[tuple, float, object]] = {}
_lock = threading.Lock()


def fingerprint(*querysets) -> tuple:
    """(count, newest updated_at) for each queryset, in order."""
    parts = []
    for queryset in querysets:
        row = queryset.order_by().aggregate(n=Count("pk"), t=Max("updated_at"))
        parts.append((row["n"], row["t"]))
    return tuple(parts)


def cached_list(key: str, current: tuple, build, *, ttl: float = TTL_SECONDS):
    """Return the memoised value for ``key`` unless ``current`` moved or it expired."""
    now = time.monotonic()
    hit = _store.get(key)
    if hit is not None and hit[0] == current and now - hit[1] < ttl:
        return hit[2]
    value = build()
    with _lock:
        _store[key] = (current, now, value)
    return value


def clear():
    with _lock:
        _store.clear()
