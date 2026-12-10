"""Teacher side of the course, inside the staff dashboard.

Staff tick a box on a student's page to enrol them; the course panel shows who
is blocked (refreshed by HTMX every few seconds), a U1..U18 journal per level,
and per-student actions. Everything is behind the dashboard's staff gate.
"""

import csv
import json
import secrets

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import StaffAuditAction
from apps.accounts.tokens import revoke_all_for_user
from apps.dashboard import audit
from apps.dashboard.access import staff_required
from apps.dashboard.nav import page_context

from .importing import CourseImportError, import_course
from .models import (
    BlockEvent,
    Enrollment,
    EnrollmentStatus,
    ExerciseSet,
    Level,
    Stage,
    StageAttempt,
    Unit,
    UnitProgress,
)
from .services import unblock, unit_states

STAGE_LABELS = {
    Stage.READING: "Reading",
    Stage.WORDS: "So'zlar",
    Stage.EXERCISES: "Mashq",
    Stage.LISTENING: "Listening",
    Stage.DONE: "Tugadi",
}
REASON_LABELS = {"tab": "ekrandan chiqdi", "window": "boshqa oynaga o'tdi"}
ONLINE_SECONDS = 30


# --- enrolment toggle on the student page ----------------------------------------


def access_context(student):
    enrollment = Enrollment.objects.filter(user=student).select_related("level").first()
    default = enrollment.level if enrollment else Level.objects.filter(is_active=True).first()
    return {
        "enrollment": enrollment,
        "levels": Level.objects.all(),
        # Preselect the student's level, else the first one with content: a
        # "coming soon" level must never be picked just by ticking the box.
        "course_default_level": default,
    }


@staff_required
@require_POST
def course_access(request, pk):
    student = get_object_or_404(get_user_model(), pk=pk)
    enabled = request.POST.get("enabled") == "on"
    focus_mode = request.POST.get("focus_mode") == "on"
    level = Level.objects.filter(code=request.POST.get("level")).first()
    enrollment = Enrollment.objects.filter(user=student).first()

    error = None
    if enabled:
        level = level or (enrollment.level if enrollment else None)
        level = level or Level.objects.filter(is_active=True).first()
        current = enrollment.level_id if enrollment else None
        if level is None:
            error = "Avval kurs darajasini yarating."
        elif not level.is_active and level.pk != current:
            error = f"{level.code} darajasi hali yopiq (kontent yo'q)."
        elif enrollment is None:
            enrollment = Enrollment.objects.create(
                user=student, level=level, focus_mode=focus_mode, granted_by=request.user
            )
        else:
            enrollment.is_active = True
            enrollment.level = level
            enrollment.focus_mode = focus_mode
            enrollment.granted_by = enrollment.granted_by or request.user
            enrollment.save()
    elif enrollment is not None:
        # Progress is kept: unticking is "pause access", not "erase".
        enrollment.is_active = False
        enrollment.save(update_fields=["is_active", "updated_at"])

    context = access_context(student)
    context["student"] = student
    context["error"] = error
    context["saved"] = error is None
    response = render(request, "dashboard/course/access_card.html", context)
    if error is None:
        response["HX-Trigger"] = "saved"
    return response


# --- the live panel --------------------------------------------------------------


def selected_level(request):
    code = request.GET.get("level")
    level = Level.objects.filter(code=code).first() if code else None
    if level is None:
        level = (
            Level.objects.filter(is_active=True).first() or Level.objects.order_by("order").first()
        )
    return level


def percent_class(score, total):
    if not total:
        return "bg-gray-50 text-gray-500"
    ratio = score / total
    if ratio >= 0.8:
        return "bg-green-50 text-green-700"
    if ratio >= 0.5:
        return "bg-amber-50 text-amber-700"
    return "bg-red-50 text-red-700"


def cell(unit, progress):
    if progress is None:
        return {"unit": unit.order, "empty": True}
    data = {
        "unit": unit.order,
        "empty": False,
        "done": progress.stage == Stage.DONE,
        "stage": STAGE_LABELS.get(progress.stage, progress.stage),
        "reading": (
            f"{progress.reading_score}/{progress.reading_max}"
            if progress.reading_score is not None
            else None
        ),
        "vocab": (
            f"{progress.vocab_best}/{progress.vocab_max} · {progress.vocab_tries}x"
            if progress.vocab_tries
            else None
        ),
        "listening": (
            f"{progress.listening_score}/{progress.listening_max}"
            if progress.listening_score is not None
            else None
        ),
    }
    # Plain numbers for the CSV: Excel reads "9/10" as the 9th of October.
    data["raw"] = {
        "reading": progress.reading_score,
        "vocab_best": progress.vocab_best,
        "vocab_tries": progress.vocab_tries or None,
        "listening": progress.listening_score,
    }
    score = (progress.reading_score or 0) + (progress.listening_score or 0)
    total = (progress.reading_max or 0) + (progress.listening_max or 0)
    data["css"] = percent_class(score, total) if data["done"] else "bg-sky-50 text-sky-700"
    return data


def student_rows(level):
    units = list(Unit.objects.filter(level=level).order_by("order"))
    enrollments = list(
        Enrollment.objects.filter(level=level, is_active=True)
        .select_related("user")
        .order_by("user__first_name", "user__email")
    )
    progress = {}
    for p in UnitProgress.objects.filter(unit__level=level, user__in=[e.user for e in enrollments]):
        progress[(p.user_id, p.unit_id)] = p

    now = timezone.now()
    rows = []
    for enrollment in enrollments:
        user = enrollment.user
        cells, completed = [], 0
        reading = reading_max = listening = listening_max = 0
        for unit in units:
            p = progress.get((user.id, unit.id))
            cells.append(cell(unit, p))
            if p is not None:
                completed += p.stage == Stage.DONE
                reading += p.reading_score or 0
                reading_max += p.reading_max or 0
                listening += p.listening_score or 0
                listening_max += p.listening_max or 0
        rows.append(
            {
                "enrollment": enrollment,
                "user": user,
                "name": user.get_full_name() or user.email,
                "cells": cells,
                "completed": completed,
                "reading": f"{reading}/{reading_max}" if reading_max else "—",
                "listening": f"{listening}/{listening_max}" if listening_max else "—",
                "totals": (reading, reading_max, listening, listening_max),
                "online": bool(
                    enrollment.last_seen
                    and (now - enrollment.last_seen).total_seconds() < ONLINE_SECONDS
                ),
            }
        )
    return units, rows


def blocked_rows():
    rows = []
    for enrollment in (
        Enrollment.objects.filter(is_active=True, status=EnrollmentStatus.BLOCKED)
        .select_related("user", "level")
        .order_by("blocked_at")
    ):
        rows.append(
            {
                "enrollment": enrollment,
                "name": enrollment.user.get_full_name() or enrollment.user.email,
                "stage": STAGE_LABELS.get(enrollment.blocked_stage, enrollment.blocked_stage),
                "reason": REASON_LABELS.get(enrollment.block_reason, enrollment.block_reason),
            }
        )
    return rows


def live_context(request):
    level = selected_level(request)
    view = "list" if request.GET.get("view") == "list" else "journal"
    units, rows = student_rows(level) if level else ([], [])
    recent = (
        UnitProgress.objects.filter(stage=Stage.DONE, unit__level=level)
        .select_related("user", "unit")
        .order_by("-done_at")[:10]
        if level
        else []
    )
    return {
        "level": level,
        "levels": Level.objects.annotate(
            student_count=Count("enrollments", filter=Q(enrollments__is_active=True))
        ),
        "view": view,
        "units": units,
        "rows": rows,
        "blocked": blocked_rows(),
        "recent": recent,
    }


@staff_required
def course_panel(request):
    return render(
        request, "dashboard/course/panel.html", page_context(request, **live_context(request))
    )


@staff_required
def course_live(request):
    return render(request, "dashboard/course/live.html", live_context(request))


@staff_required
@require_POST
def course_unblock(request, pk):
    enrollment = get_object_or_404(Enrollment, user_id=pk)
    unblock(enrollment, request.user)
    if request.htmx:
        return course_live(request)
    messages.success(request, "Blokdan ochildi.")
    return redirect(request.POST.get("next") or "dashboard:course-panel")


# --- one student -----------------------------------------------------------------


@staff_required
def course_student(request, pk):
    enrollment = get_object_or_404(Enrollment.objects.select_related("user", "level"), user_id=pk)
    states = unit_states(enrollment.user, enrollment.level)
    trend = [
        (
            f"U{unit.order}",
            round(
                100
                * ((p.reading_score or 0) + (p.listening_score or 0))
                / max((p.reading_max or 0) + (p.listening_max or 0), 1)
            ),
        )
        for unit, p, state in states
        if state == "done"
    ]
    return render(
        request,
        "dashboard/course/student.html",
        page_context(
            request,
            enrollment=enrollment,
            student=enrollment.user,
            units=[
                {"unit": unit, "state": state, "cell": cell(unit, p)} for unit, p, state in states
            ],
            blocks=BlockEvent.objects.filter(user=enrollment.user).select_related("unit")[:50],
            reason_labels=REASON_LABELS,
            trend=trend,
        ),
    )


@staff_required
@require_POST
def course_reset_password(request, pk):
    enrollment = get_object_or_404(Enrollment.objects.select_related("user"), user_id=pk)
    user = enrollment.user
    if user.is_staff:
        messages.error(request, "Staff parolini bu yerdan tiklab bo'lmaydi.")
        return redirect("dashboard:course-student", pk=pk)
    temporary = "-".join(secrets.token_hex(2) for _ in range(3))
    user.set_password(temporary)
    user.save(update_fields=["password"])
    revoke_all_for_user(user)
    messages.success(
        request,
        f"Yangi vaqtinchalik parol: {temporary} — o'quvchiga bering, bu yerda qayta ko'rinmaydi.",
    )
    return redirect("dashboard:course-student", pk=pk)


@staff_required
@require_POST
def course_reset_progress(request, pk):
    enrollment = get_object_or_404(Enrollment, user_id=pk)
    level_units = Unit.objects.filter(level=enrollment.level)
    UnitProgress.objects.filter(user_id=pk, unit__in=level_units).delete()
    ExerciseSet.objects.filter(user_id=pk, unit__in=level_units).delete()
    StageAttempt.objects.filter(user_id=pk, unit__in=level_units).delete()
    messages.success(request, "Progress tozalandi.")
    return redirect("dashboard:course-student", pk=pk)


@staff_required
@require_POST
def course_revoke(request, pk):
    enrollment = get_object_or_404(Enrollment, user_id=pk)
    enrollment.is_active = False
    enrollment.save(update_fields=["is_active", "updated_at"])
    messages.success(request, "Kursga ruxsat olib tashlandi. Progress saqlanib qoldi.")
    return redirect("dashboard:user-detail", pk=pk)


# --- export and import -----------------------------------------------------------


def blank(value):
    return "" if value is None else value


def spreadsheet_safe(text):
    """Stop a student-chosen name from running as a formula in Excel."""
    text = str(text)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@staff_required
def course_export(request):
    level = selected_level(request)
    units, rows = student_rows(level) if level else ([], [])
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    code = level.code if level else "course"
    response["Content-Disposition"] = f'attachment; filename="englishup-{code}.csv"'
    # BOM, so Excel opens the Uzbek letters as UTF-8 instead of guessing.
    response.write("﻿")
    writer = csv.writer(response)
    header = [
        "Name",
        "Email",
        "Level",
        "Units done",
        "Reading score",
        "Reading max",
        "Listening score",
        "Listening max",
        "Leaves",
    ]
    for unit in units:
        n = unit.order
        header += [
            f"U{n} reading",
            f"U{n} words best",
            f"U{n} words tries",
            f"U{n} listening",
        ]
    writer.writerow(header)
    for row in rows:
        line = [
            spreadsheet_safe(row["name"]),
            spreadsheet_safe(row["user"].email or ""),
            code,
            row["completed"],
            *row["totals"],
            row["enrollment"].leaves_count,
        ]
        for c in row["cells"]:
            raw = c.get("raw") or {}
            line += [
                blank(raw.get("reading")),
                blank(raw.get("vocab_best")),
                blank(raw.get("vocab_tries")),
                blank(raw.get("listening")),
            ]
        writer.writerow(line)
    return response


@staff_required
def course_import(request):
    problems = []
    if request.method == "POST":
        upload = request.FILES.get("file")
        source = upload.read().decode("utf-8", errors="replace") if upload else ""
        if not source.strip():
            problems = ["JSON faylni tanlang."]
        else:
            try:
                document = json.loads(source)
            except json.JSONDecodeError as cause:
                problems = [f"JSON xato: {cause.msg} (line {cause.lineno}, column {cause.colno})."]
            else:
                try:
                    with audit.bulk(action=StaffAuditAction.IMPORTED, detail="JSON import") as log:
                        level, count = import_course(document)
                        log["obj"], log["count"] = level, count
                except CourseImportError as rejected:
                    problems = rejected.problems
                else:
                    messages.success(request, f"{level.code}: {count} ta unit import qilindi.")
                    return redirect(f"{reverse('dashboard:course-panel')}?level={level.code}")
    return render(request, "dashboard/course/import.html", page_context(request, problems=problems))
