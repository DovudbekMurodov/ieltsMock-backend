"""Content folders in the dashboard: every skill's list page is a folder grid.

A folder is a ``content.Pack``. Staff create, rename, reorder and delete them,
move items between them, and decide who sees a private one. The rules for who
sees what in the app are in ``apps/content/access.py``; this module only edits.

URL names start with ``test-``, ``writing-``, ``speaking-`` or ``hx-`` so the
dashboard's section map files them under Content.
"""

import re

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Max, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.models import StaffAuditAction
from apps.content.models import Pack, PackAccess, Test
from apps.speaking.models import SpeakingTopic
from apps.writing.models import WritingTask

from . import audit
from .folder_permission import folder_manager_required
from .nav import page_context

LOOSE = "none"

SKILLS = {
    "reading": {
        "create": "dashboard:test-create",
        "new": "New test",
        "label": "Reading",
        "title": "Reading tests",
        "list": "dashboard:test-list",
        "folder": "dashboard:test-folder",
        "noun": "test",
        "nouns": "tests",
    },
    "listening": {
        "create": "dashboard:test-create",
        "new": "New test",
        "label": "Listening",
        "title": "Listening tests",
        "list": "dashboard:listening-list",
        "folder": "dashboard:test-folder-listening",
        "noun": "test",
        "nouns": "tests",
    },
    "writing": {
        "create": "dashboard:writing-create",
        "new": "New task",
        "label": "Writing",
        "title": "Writing tasks",
        "list": "dashboard:writing-list",
        "folder": "dashboard:writing-folder",
        "noun": "task",
        "nouns": "tasks",
    },
    "speaking": {
        "create": "dashboard:speaking-create",
        "new": "New topic",
        "label": "Speaking",
        "title": "Speaking topics",
        "list": "dashboard:speaking-list",
        "folder": "dashboard:speaking-folder",
        "noun": "topic",
        "nouns": "topics",
    },
}

SEARCH_LIMIT = 60
USER_SEARCH_LIMIT = 10
EMAIL_SPLIT = re.compile(r"[\s,;]+")


# --- items per skill ------------------------------------------------------------


def base_items(skill):
    if skill in ("reading", "listening"):
        return Test.objects.filter(skill=skill)
    if skill == "writing":
        return WritingTask.objects.all()
    return SpeakingTopic.objects.all()


def card_items(skill):
    """Items with what their dashboard card shows, in one query plus prefetches."""
    items = base_items(skill)
    if skill in ("reading", "listening"):
        return items.annotate(question_total=Count("questions", distinct=True))
    if skill == "writing":
        return items.annotate(answer_total=Count("model_answers", distinct=True))
    return items.select_related("cue_card").annotate(item_total=Count("items", distinct=True))


def item_order(skill):
    tail = "title" if skill in ("reading", "listening", "speaking") else "slug"
    return ("pack_position", tail, "pk")


def search_filter(skill, query):
    q = Q(slug__icontains=query)
    if skill == "writing":
        return q | Q(prompt__icontains=query) | Q(pack_label__icontains=query)
    return q | Q(title__icontains=query) | Q(pack_label__icontains=query)


def folder_url(skill, key):
    return reverse(SKILLS[skill]["folder"], args=[key])


def list_url(skill):
    return reverse(SKILLS[skill]["list"])


def item_home(skill, pack_id):
    """Where "back" goes from an item: its folder, or the skill's folder grid."""
    return folder_url(skill, pack_id) if pack_id else list_url(skill)


def requested_folder(request, skills):
    """The folder a "New test" button inside a folder asked for (``?folder=``)."""
    key = request.GET.get("folder", "")
    if not key.isdigit():
        return None
    return Pack.objects.filter(pk=int(key), skill__in=skills).first()


def skill_or_404(skill):
    if skill not in SKILLS:
        raise Http404
    return skill


def back(request, fallback):
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return redirect(target)
    return redirect(fallback)


def unique_slug(skill, title):
    base = f"{skill}-{slugify(title)[:90] or 'folder'}"
    slug, n = base, 2
    while Pack.objects.filter(slug=slug).exists():
        slug, n = f"{base}-{n}", n + 1
    return slug


def append_to(folder, items, skill):
    """Move ``items`` to the end of ``folder`` (None: out of every folder)."""
    model = base_items(skill).model
    start = 0
    if folder is not None:
        start = model.objects.filter(pack=folder).aggregate(m=Max("pack_position"))["m"] or 0
    items = list(items)
    # updated_at is set by hand: bulk_update skips auto_now, and the public list
    # memo (apps/common/listcache) notices changes through it.
    now = timezone.now()
    for offset, item in enumerate(items, start=1):
        item.pack = folder
        item.pack_position = start + offset if folder is not None else None
        item.updated_at = now
    model.objects.bulk_update(items, ["pack", "pack_position", "updated_at"])
    return len(items)


# --- pages ----------------------------------------------------------------------


def folder_grid(request, skill):
    meta = SKILLS[skill]
    query = request.GET.get("q", "").strip()

    folders = list(
        Pack.objects.filter(skill=skill)
        .annotate(member_total=Count("access", distinct=True))
        .order_by("order", "title")
    )
    counts = dict(base_items(skill).order_by().values_list("pack_id").annotate(n=Count("pk")))
    for folder in folders:
        folder.item_total = counts.get(folder.pk, 0)

    results = None
    if query:
        results = list(
            card_items(skill)
            .filter(search_filter(skill, query))
            .select_related("pack")
            .order_by("pack__order", *item_order(skill))[:SEARCH_LIMIT]
        )

    return render(
        request,
        "dashboard/folder_grid.html",
        page_context(
            request,
            skill=skill,
            meta=meta,
            page_title=meta["title"],
            folders=folders,
            loose_total=counts.get(None, 0),
            item_total=sum(counts.values()),
            query=query,
            results=results,
            search_limit=SEARCH_LIMIT,
            move_targets=folders,
        ),
    )


@folder_manager_required
def folder_detail(request, key, skill):
    meta = SKILLS[skill]
    folder = None
    if key != LOOSE:
        if not key.isdigit():
            raise Http404
        folder = get_object_or_404(
            Pack.objects.annotate(member_total=Count("access", distinct=True)),
            pk=int(key),
            skill=skill,
        )
    items = list(card_items(skill).filter(pack=folder).order_by(*item_order(skill)))
    others = Pack.objects.filter(skill=skill).order_by("order", "title")
    if folder is not None:
        others = others.exclude(pk=folder.pk)
    grants = (
        PackAccess.objects.filter(pack=folder).select_related("user").order_by("user__email")
        if folder
        else []
    )
    return render(
        request,
        "dashboard/folder_detail.html",
        page_context(
            request,
            skill=skill,
            meta=meta,
            folder=folder,
            items=items,
            move_targets=list(others),
            grants=grants,
            here=request.get_full_path(),
        ),
    )


@folder_manager_required
@require_GET
def user_search(request, pk):
    folder = get_object_or_404(Pack, pk=pk)
    query = request.GET.get("q", "").strip()
    users = []
    if len(query) >= 2:
        users = list(
            get_user_model()
            .objects.filter(
                Q(email__icontains=query)
                | Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
            )
            .exclude(pk__in=PackAccess.objects.filter(pack=folder).values("user_id"))
            .order_by("email")[:USER_SEARCH_LIMIT]
        )
    return render(
        request,
        "dashboard/partials/folder_user_results.html",
        {"folder": folder, "users": users, "query": query},
    )


# --- folder actions -------------------------------------------------------------


@folder_manager_required
@require_POST
def folder_create(request, skill):
    skill_or_404(skill)
    # The folder picker on the content forms creates one in place and wants
    # the new folder back, not a page.
    wants_json = "application/json" in request.headers.get("Accept", "")
    title = request.POST.get("title", "").strip()[:200]
    if not title:
        if wants_json:
            return JsonResponse({"error": "Papka nomini yozing."}, status=400)
        messages.error(request, "Papka nomini yozing.")
        return redirect(list_url(skill))
    last = Pack.objects.filter(skill=skill).aggregate(m=Max("order"))["m"]
    folder = Pack.objects.create(
        slug=unique_slug(skill, title),
        skill=skill,
        title=title,
        order=0 if last is None else last + 1,
    )
    if wants_json:
        return JsonResponse(
            {"id": str(folder.pk), "title": folder.title, "skill": skill}, status=201
        )
    messages.success(request, f"“{title}” papkasi yaratildi.")
    return redirect(folder_url(skill, folder.pk))


@folder_manager_required
@require_POST
def folder_rename(request, pk):
    folder = get_object_or_404(Pack, pk=pk)
    title = request.POST.get("title", "").strip()[:200]
    if title:
        folder.title = title
        folder.description = request.POST.get("description", folder.description).strip()[:255]
        folder.save(update_fields=["title", "description", "updated_at"])
        messages.success(request, "Papka saqlandi.")
    return back(request, folder_url(folder.skill, folder.pk))


@folder_manager_required
@require_POST
def folder_reorder(request, pk, direction):
    folder = get_object_or_404(Pack, pk=pk)
    with transaction.atomic():
        siblings = list(
            Pack.objects.select_for_update().filter(skill=folder.skill).order_by("order", "title")
        )
        i = next(n for n, p in enumerate(siblings) if p.pk == folder.pk)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(siblings):
            siblings[i], siblings[j] = siblings[j], siblings[i]
        now = timezone.now()
        for n, pack in enumerate(siblings):
            pack.order = n
            pack.updated_at = now
        Pack.objects.bulk_update(siblings, ["order", "updated_at"])
    audit.note(folder, StaffAuditAction.REORDERED, f"moved {direction}")
    return back(request, list_url(folder.skill))


@folder_manager_required
@require_POST
def folder_delete(request, pk):
    folder = get_object_or_404(Pack, pk=pk)
    skill = folder.skill
    items = base_items(skill).filter(pack=folder)
    with transaction.atomic():
        if items.exists():
            target_key = request.POST.get("move_to", "")
            if not target_key:
                messages.error(
                    request,
                    "Papka bo'sh emas. Avval elementlarni boshqa papkaga ko'chiring "
                    "yoki o'chirishda qaysi papkaga ko'chirishni tanlang.",
                )
                return redirect(folder_url(skill, folder.pk))
            target = None
            if target_key != LOOSE:
                target = get_object_or_404(
                    Pack.objects.exclude(pk=folder.pk), pk=target_key, skill=skill
                )
            moved = append_to(target, items.order_by(*item_order(skill)), skill)
            audit.note(
                target,
                StaffAuditAction.BULK,
                f"moved here from deleted folder “{folder.title}”",
                count=moved,
                label=f"No folder ({skill})",
            )
        title = folder.title
        folder.delete()
    messages.success(request, f"“{title}” papkasi o'chirildi.")
    return redirect(list_url(skill))


@folder_manager_required
@require_POST
def items_move(request, skill):
    skill_or_404(skill)
    ids = [int(i) for i in request.POST.getlist("items") if i.isdigit()]
    target_key = request.POST.get("target", "")
    if not ids or not target_key:
        messages.error(request, "Elementlarni va papkani tanlang.")
        return back(request, list_url(skill))
    target = None
    if target_key != LOOSE:
        target = get_object_or_404(Pack, pk=target_key, skill=skill)
    with transaction.atomic():
        moving = base_items(skill).filter(pk__in=ids).order_by("pack__order", *item_order(skill))
        if target is not None:
            moving = moving.exclude(pack=target)
        moved = append_to(target, moving, skill)
        audit.note(
            target,
            StaffAuditAction.BULK,
            "items moved in",
            count=moved,
            label=f"No folder ({skill})",
        )
    where = f"“{target.title}”" if target else "Papkasiz"
    messages.success(request, f"{moved} ta element {where} ga ko'chirildi.")
    return back(request, list_url(skill))


# --- access ---------------------------------------------------------------------


@folder_manager_required
@require_POST
def folder_visibility(request, pk):
    folder = get_object_or_404(Pack, pk=pk)
    value = request.POST.get("visibility")
    if value in Pack.Visibility.values and value != folder.visibility:
        folder.visibility = value
        folder.save(update_fields=["visibility", "updated_at"])
        label = Pack.Visibility(value).label
        messages.success(request, f"“{folder.title}” endi {label.lower()}.")
    return back(request, folder_url(folder.skill, folder.pk))


@folder_manager_required
@require_POST
def access_add(request, pk):
    folder = get_object_or_404(Pack, pk=pk)
    users = get_user_model().objects
    found, missing = [], []

    if request.POST.get("user"):
        found = list(users.filter(pk=request.POST["user"]))
    emails = [e for e in EMAIL_SPLIT.split(request.POST.get("emails", "")) if e]
    if emails:
        lowered = {e.lower(): e for e in emails[:500]}
        any_of = Q()
        for email in lowered:
            any_of |= Q(email__iexact=email)
        matched = list(users.filter(any_of))
        found += matched
        known = {u.email.lower() for u in matched}
        missing = [original for key, original in lowered.items() if key not in known]

    existing = set(PackAccess.objects.filter(pack=folder).values_list("user_id", flat=True))
    fresh = {u.pk: u for u in found if u.pk not in existing}
    PackAccess.objects.bulk_create(
        [PackAccess(pack=folder, user=u, granted_by=request.user) for u in fresh.values()],
        ignore_conflicts=True,
    )
    if fresh:
        granted = ", ".join(sorted(u.email or str(u) for u in fresh.values()))
        audit.note(
            folder,
            StaffAuditAction.PERMISSION,
            f"access granted: {granted}",
            count=len(fresh),
            changes={"fields": {"access": [None, granted[:500]]}},
        )
        messages.success(request, f"{len(fresh)} ta foydalanuvchiga ruxsat berildi.")
    elif found:
        messages.success(request, "Bu foydalanuvchilarda ruxsat allaqachon bor.")
    if missing:
        messages.error(request, "Topilmadi: " + ", ".join(missing[:20]))
    return back(request, folder_url(folder.skill, folder.pk))


@folder_manager_required
@require_POST
def access_remove(request, pk, user_pk):
    folder = get_object_or_404(Pack, pk=pk)
    PackAccess.objects.filter(pack=folder, user_id=user_pk).delete()
    messages.success(request, "Ruxsat olib tashlandi.")
    return back(request, folder_url(folder.skill, folder.pk))
