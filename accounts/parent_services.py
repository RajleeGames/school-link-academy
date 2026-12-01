"""Parent-facing summaries. Every query is bounded to the selected school."""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from attendance.models import StudentAttendance
from exams.models import ExamResult
from fees.models import FeePayment, StudentInvoice
from students.models import ParentGuardian

from .models import (
    ParentMessage, ParentNotificationRead, ParentPortalDocument,
    ParentPortalNotice, SchoolCalendarEvent,
)


def parent_for_request(request):
    school = getattr(request, "school", None)
    if not school:
        return None
    return ParentGuardian.objects.filter(school_id=school.pk, user=request.user).first()


def parent_audience(parent):
    """The published item is global, for one of this parent's classes, or for a child."""
    students = list(parent.students.filter(school_id=parent.school_id).select_related("class_level", "stream"))
    student_ids = [s.pk for s in students]
    class_ids = [s.class_level_id for s in students]
    audience = (
        Q(student__isnull=True, class_level__isnull=True)
        | Q(student_id__in=student_ids)
        | Q(student__isnull=True, class_level_id__in=class_ids)
    )
    return students, audience


def visible_parent_notices(parent, *, limit=30):
    _, audience = parent_audience(parent)
    records = ParentPortalNotice.objects.filter(school_id=parent.school_id, is_published=True).filter(audience)
    return list(records.distinct().order_by("-created_at", "-pk")[:limit])


def visible_parent_documents(parent, *, limit=50):
    _, audience = parent_audience(parent)
    records = ParentPortalDocument.objects.filter(school_id=parent.school_id, is_published=True).filter(audience)
    return list(records.distinct().order_by("-created_at", "-pk")[:limit])


def parent_summary(parent):
    """Read-only notification preview; no SMS dispatch or background mutation."""
    students, _ = parent_audience(parent)
    student_ids = [s.pk for s in students]
    today = timezone.localdate()
    balance = Decimal("0")
    upcoming = []
    invoices = StudentInvoice.objects.filter(
        school_id=parent.school_id, student_id__in=student_ids,
    ).exclude(status="cancelled").select_related("student").order_by("due_date", "pk")
    for invoice in invoices:
        outstanding = invoice.balance
        balance += outstanding
        if outstanding > 0 and invoice.due_date and invoice.due_date <= today + timedelta(days=14):
            upcoming.append({
                "key": f"fee:{invoice.pk}", "kind": "fee", "title": "Fee balance reminder", "student": invoice.student.full_name,
                "date": invoice.due_date, "detail": f"TZS {outstanding:,.0f} outstanding",
                "url": reverse("parent_student_invoices", args=[invoice.student_id]),
            })
    payments = list(FeePayment.objects.filter(
        school_id=parent.school_id, invoice__student_id__in=student_ids,
        invoice__school_id=parent.school_id, status="confirmed",
    ).select_related("invoice__student").order_by("-payment_date", "-pk")[:5])
    present = StudentAttendance.objects.filter(
        school_id=parent.school_id, student_id__in=student_ids,
        date__gte=today - timedelta(days=30), status="present",
    ).count()
    absent_records = StudentAttendance.objects.filter(
        school_id=parent.school_id, student_id__in=student_ids,
        date__gte=today - timedelta(days=7), status="absent",
    ).select_related("student").order_by("-date", "-pk")[:12]
    absent = StudentAttendance.objects.filter(
        school_id=parent.school_id, student_id__in=student_ids,
        date__gte=today - timedelta(days=30), status="absent",
    ).count()
    result_records = ExamResult.objects.filter(
        school_id=parent.school_id, student_id__in=student_ids,
        exam__school_id=parent.school_id, exam__status="published", exam__is_active=True,
    ).select_related("student", "exam").order_by("-exam__start_date", "-pk")[:60]
    notifications = []
    for notice in visible_parent_notices(parent, limit=15):
        notifications.append({
            "key": f"notice:{notice.pk}", "kind": "notice", "title": notice.title, "student": "", "detail": notice.body,
            "date": timezone.localdate(notice.created_at), "url": reverse("parent_notifications"),
        })
    notifications.extend(upcoming[:15])
    for entry in absent_records:
        notifications.append({
            "key": f"absence:{entry.pk}", "kind": "attendance", "title": "Absence recorded", "student": entry.student.full_name,
            "date": entry.date, "detail": "Please contact the school if this needs clarification.",
            "url": reverse("parent_student_attendance", args=[entry.student_id]),
        })
    seen = set()
    for result in result_records:
        key = (result.student_id, result.exam_id)
        if key in seen:
            continue
        seen.add(key)
        notifications.append({
            "key": f"result:{result.student_id}:{result.exam_id}", "kind": "result", "title": "Exam results published", "student": result.student.full_name,
            "date": result.exam.start_date, "detail": result.exam.name,
            "url": reverse("parent_student_results", args=[result.student_id]),
        })
    for reply in ParentMessage.objects.filter(
        school_id=parent.school_id, conversation__parent_id=parent.pk,
        conversation__school_id=parent.school_id, sender_role="staff",
    ).select_related("conversation").order_by("-created_at", "-pk")[:12]:
        notifications.append({
            "key": f"reply:{reply.pk}", "kind": "notice", "title": "School replied to your message",
            "student": "", "date": timezone.localdate(reply.created_at),
            "detail": reply.conversation.subject,
            "url": reverse("parent_conversation_detail", args=[reply.conversation_id]),
        })
    class_ids = {student.class_level_id for student in students}
    for event in SchoolCalendarEvent.objects.filter(
        school_id=parent.school_id, is_published=True,
        start_date__gte=today, start_date__lte=today + timedelta(days=30),
    ).filter(Q(class_level__isnull=True) | Q(class_level_id__in=class_ids))[:12]:
        notifications.append({
            "key": f"calendar:{event.pk}", "kind": "notice", "title": event.title,
            "student": "", "date": event.start_date, "detail": event.description,
            "url": reverse("parent_calendar"),
        })
    notifications.sort(key=lambda item: item["date"], reverse=True)
    notifications = notifications[:30]
    read_keys = set(ParentNotificationRead.objects.filter(
        school_id=parent.school_id, parent_id=parent.pk,
        notification_key__in=[item["key"] for item in notifications],
    ).values_list("notification_key", flat=True))
    for item in notifications:
        item["is_read"] = item["key"] in read_keys
    return {
        "students": students, "balance": balance, "recent_payments": payments,
        "present_days": present, "absent_days": absent,
        "notifications": notifications, "unread_count": sum(not item["is_read"] for item in notifications),
        "recent_documents": visible_parent_documents(parent, limit=5),
    }
