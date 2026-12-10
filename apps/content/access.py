"""Who can see which folder (pack), and so which test, task or topic.

    public pack   everyone, guests included
    private pack  the users on its access list, and staff
    no pack       everyone (nothing new is hidden by leaving it out of a folder)

Every public content endpoint filters through ``visible_q``, which adds one
subquery to the query the view already runs: no extra round trip per item and
no join that could duplicate rows. Hidden items 404 like missing ones, so a
private folder's names never leak through a direct URL.

Attempts, submissions and sessions a user already has are looked up by owner,
not through here, so their history stays readable after a folder closes.
"""

from django.db.models import Q
from django.utils.cache import patch_vary_headers

from apps.common.middleware import cache_public

from .models import Pack, PackAccess


def sees_everything(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def visible_q(user, field: str = "pack") -> Q:
    """Filter for items whose ``field`` pack ``user`` may see."""
    if sees_everything(user):
        return Q()
    q = Q(**{f"{field}__isnull": True}) | Q(**{f"{field}__visibility": Pack.Visibility.PUBLIC})
    if user is not None and user.is_authenticated:
        granted = PackAccess.objects.filter(user=user).values("pack_id")
        q |= Q(**{f"{field}_id__in": granted})
    return q


def visible_packs(user):
    """Packs ``user`` may see; the pack-level version of ``visible_q``."""
    if sees_everything(user):
        return Pack.objects.all()
    q = Q(visibility=Pack.Visibility.PUBLIC)
    if user is not None and user.is_authenticated:
        q |= Q(pk__in=PackAccess.objects.filter(user=user).values("pack_id"))
    return Pack.objects.filter(q)


def visible_payloads(items: list[dict], user) -> list[dict]:
    """Drop list items in folders ``user`` may not see.

    The big lists are built once per worker for everyone (apps/common/listcache)
    and filtered here per request, so the memo never holds one reader's view.
    Costs one query for a signed-in non-staff reader, none for a guest.
    """
    if sees_everything(user):
        return items
    granted = set()
    if user is not None and user.is_authenticated:
        granted = set(PackAccess.objects.filter(user=user).values_list("pack__slug", flat=True))
    return [
        item
        for item in items
        if item["pack"] is None
        or item["pack"]["visibility"] == Pack.Visibility.PUBLIC
        or item["pack"]["id"] in granted
    ]


def can_see_pack(user, pack) -> bool:
    if pack is None or pack.visibility == Pack.Visibility.PUBLIC or sees_everything(user):
        return True
    return bool(
        user is not None
        and user.is_authenticated
        and PackAccess.objects.filter(pack=pack, user=user).exists()
    )


def cache_for_viewer(response, request, *, max_age: int, stale_while_revalidate=None):
    """Public caching for guests only.

    A signed-in reader may get private folders in the same URL's answer, so
    theirs stays private (the middleware's default), and the guest copy varies
    on Authorization so no cache hands it to a signed-in request or back.
    """
    if request.user.is_authenticated:
        return response
    cache_public(response, max_age=max_age, stale_while_revalidate=stale_while_revalidate)
    patch_vary_headers(response, ("Authorization",))
    return response
