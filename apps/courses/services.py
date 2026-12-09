"""Course rules shared by the student API and the staff dashboard."""

from django.db import transaction
from django.utils import timezone

from .models import (
    STAGE_ORDER,
    BlockEvent,
    Enrollment,
    EnrollmentStatus,
    Stage,
    Unit,
    UnitProgress,
)


def active_enrollment(user):
    if not user or not user.is_authenticated:
        return None
    try:
        enrollment = Enrollment.objects.select_related("level").get(user=user)
    except Enrollment.DoesNotExist:
        return None
    return enrollment if enrollment.is_active else None


def course_summary(user):
    """What the user payload says about the course: null unless enrolled."""
    enrollment = active_enrollment(user)
    if enrollment is None:
        return None
    return {
        "level": enrollment.level.code,
        "title": enrollment.level.title,
        "focusMode": enrollment.focus_mode,
    }


def unit_states(user, level):
    """[(unit, progress | None, state)] in order. A unit opens when the one
    before it is done; the first is always open."""
    units = list(Unit.objects.filter(level=level).order_by("order"))
    progress = {p.unit_id: p for p in UnitProgress.objects.filter(user=user, unit__level=level)}
    rows = []
    previous_done = True
    for unit in units:
        p = progress.get(unit.id)
        if p is not None and p.stage == Stage.DONE:
            state = "done"
        elif not previous_done:
            state = "locked"
        elif p is None:
            state = "new"
        else:
            state = "in_progress"
        rows.append((unit, p, state))
        previous_done = state == "done"
    return rows


def stage_reached(progress, stage) -> bool:
    return progress is not None and STAGE_ORDER.index(progress.stage) >= STAGE_ORDER.index(stage)


@transaction.atomic
def block(enrollment, *, unit=None, stage="", reason="tab"):
    enrollment = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    if enrollment.is_blocked:
        # Already waiting for the teacher; a second event from the same
        # departure (blur then visibilitychange) is not a second leave.
        return enrollment
    now = timezone.now()
    enrollment.status = EnrollmentStatus.BLOCKED
    enrollment.leaves_count += 1
    enrollment.blocked_at = now
    enrollment.blocked_unit = unit.order if unit else None
    enrollment.blocked_stage = stage or ""
    enrollment.block_reason = reason
    enrollment.save(
        update_fields=[
            "status",
            "leaves_count",
            "blocked_at",
            "blocked_unit",
            "blocked_stage",
            "block_reason",
            "updated_at",
        ]
    )
    BlockEvent.objects.create(user=enrollment.user, unit=unit, stage=stage or "", reason=reason)
    return enrollment


@transaction.atomic
def unblock(enrollment, by):
    enrollment = Enrollment.objects.select_for_update().get(pk=enrollment.pk)
    if not enrollment.is_blocked:
        return enrollment
    enrollment.status = EnrollmentStatus.ACTIVE
    enrollment.blocked_at = None
    enrollment.blocked_unit = None
    enrollment.blocked_stage = ""
    enrollment.block_reason = ""
    enrollment.save(
        update_fields=[
            "status",
            "blocked_at",
            "blocked_unit",
            "blocked_stage",
            "block_reason",
            "updated_at",
        ]
    )
    BlockEvent.objects.filter(user=enrollment.user, unblocked_at__isnull=True).update(
        unblocked_at=timezone.now(), unblocked_by=by
    )
    return enrollment
