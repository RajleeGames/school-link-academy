"""Phase 9 guardian self-service; no direct SMS or unapproved school mutations."""

from datetime import timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, CharField, Exists, IntegerField, OuterRef, Q, Subquery, Value, When
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.decorators import permission_required
from communications.models import ParentSMSConsent
from exams.models import Exam, ExamResult
from homework.models import Homework
from students.models import ParentGuardian, Student

from .models import (
    ParentConversation, ParentLeaveRequest, ParentMessage, ParentNotificationRead,
    ParentProfileChangeRequest, SchoolCalendarEvent,
)
from .parent_services import parent_for_request, parent_summary
from .phase9_forms import (
    ParentConversationForm, ParentLeaveForm, ParentMessageForm, ParentProfileChangeForm,
    SchoolCalendarEventForm, StaffRequestReviewForm,
)


def require_parent(request):
    parent = parent_for_request(request)
    if parent is None:
        raise Http404("Parent profile not found in this school")
    return parent


def child_for_parent(request, parent, student_id):
    return get_object_or_404(
        Student.objects.filter(school_id=request.school.pk, parent_guardian_id=parent.pk),
        pk=student_id,
    )


def homework_scope(children):
    """Match a specific child's class *and* stream, never cross-product pairs."""
    allowed = Q(pk__in=[])
    for child in children:
        stream = Q(stream__isnull=True)
        if child.stream_id:
            stream |= Q(stream_id=child.stream_id)
        allowed |= Q(class_level_id=child.class_level_id) & stream
    return allowed


@permission_required("parent.portal.view")
def parent_conversations(request):
    parent = require_parent(request)
    conversations = ParentConversation.objects.filter(
        school_id=request.school.pk, parent_id=parent.pk,
    ).select_related("student")
    return render(request, "accounts/phase9_parent_conversations.html", {
        "parent": parent, "conversations": conversations,
    })


@permission_required("parent.portal.view")
def parent_conversation_create(request):
    parent = require_parent(request)
    form = ParentConversationForm(request.POST or None, parent=parent)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            conversation = ParentConversation.objects.create(
                school_id=request.school.pk, parent=parent,
                student=form.cleaned_data["student"], subject=form.cleaned_data["subject"],
            )
            ParentMessage.objects.create(
                school_id=request.school.pk, conversation=conversation,
                sender=request.user, sender_role="parent", body=form.cleaned_data["body"],
            )
        messages.success(request, "Your message was sent to the school inbox.")
        return redirect("parent_conversation_detail", pk=conversation.pk)
    return render(request, "accounts/phase9_message_new.html", {"form": form})


@permission_required("parent.portal.view")
def parent_conversation_detail(request, pk):
    parent = require_parent(request)
    conversation = get_object_or_404(ParentConversation.objects.filter(
        school_id=request.school.pk, parent_id=parent.pk,
    ).select_related("student"), pk=pk)
    form = ParentMessageForm(request.POST or None)
    if request.method == "POST":
        if conversation.is_closed:
            raise PermissionDenied("This thread is closed.")
        if form.is_valid():
            ParentMessage.objects.create(
                school_id=request.school.pk, conversation=conversation,
                sender=request.user, sender_role="parent", body=form.cleaned_data["body"],
            )
            conversation.save(update_fields=["updated_at"])
            return redirect("parent_conversation_detail", pk=conversation.pk)
    return render(request, "accounts/phase9_thread.html", {
        "conversation": conversation, "thread_messages": conversation.messages.filter(school_id=request.school.pk),
        "form": form, "is_staff_view": False,
    })


@permission_required("parents.manage")
def staff_parent_inbox(request):
    query = request.GET.get("q", "").strip()[:100]
    status = request.GET.get("status", "all").strip()
    if status not in ("all", "needs_reply", "open", "closed"):
        status = "all"
    latest = ParentMessage.objects.filter(
        school_id=request.school.pk, conversation_id=OuterRef("pk"),
    ).order_by("-created_at", "-pk")
    all_threads = ParentConversation.objects.filter(
        school_id=request.school.pk,
    ).annotate(
        latest_sender_role=Subquery(latest.values("sender_role")[:1]),
        latest_body=Subquery(latest.values("body")[:1]),
    )
    conversations = all_threads.select_related("parent", "student__class_level", "student__stream")
    if query:
        conversations = conversations.filter(
            Q(subject__icontains=query) | Q(parent__full_name__icontains=query)
            | Q(parent__phone__icontains=query) | Q(student__first_name__icontains=query)
            | Q(student__last_name__icontains=query),
        )
    if status == "needs_reply":
        conversations = conversations.filter(is_closed=False, latest_sender_role="parent")
    elif status == "open":
        conversations = conversations.filter(is_closed=False)
    elif status == "closed":
        conversations = conversations.filter(is_closed=True)
    paginated = Paginator(conversations.order_by("-updated_at", "-pk"), 20).get_page(request.GET.get("page"))
    return render(request, "accounts/phase9_parent_conversations.html", {
        "is_staff_view": True,
        "conversations": paginated,
        "query": query, "status": status,
        "inbox_total": all_threads.count(),
        "inbox_needs_reply": all_threads.filter(is_closed=False, latest_sender_role="parent").count(),
        "inbox_open": all_threads.filter(is_closed=False).count(),
        "inbox_closed": all_threads.filter(is_closed=True).count(),
    })


@permission_required("parents.manage")
def staff_parent_thread(request, pk):
    conversation = get_object_or_404(ParentConversation.objects.filter(
        school_id=request.school.pk,
    ).select_related("parent", "student__class_level", "student__stream"), pk=pk)
    back = request.POST.get("back", "") if request.method == "POST" else request.GET.get("back", "")
    default_back = reverse("staff_parent_inbox")
    if not ((back == default_back or back.startswith(default_back + "?"))
            and url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure())):
        back = default_back
    detail_url = reverse("staff_parent_thread", args=[pk]) + "?" + urlencode({"back": back})
    form = ParentMessageForm(request.POST or None)
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("close", "reopen"):
            conversation.is_closed = action == "close"
            conversation.save(update_fields=["is_closed", "updated_at"])
            return redirect(detail_url)
        if conversation.is_closed:
            raise PermissionDenied("Reopen the conversation before replying.")
        if form.is_valid():
            ParentMessage.objects.create(
                school_id=request.school.pk, conversation=conversation,
                sender=request.user, sender_role="staff", body=form.cleaned_data["body"],
            )
            conversation.save(update_fields=["updated_at"])
            return redirect(detail_url)
    return render(request, "accounts/phase9_thread.html", {
        "conversation": conversation, "thread_messages": conversation.messages.filter(school_id=request.school.pk),
        "form": form, "is_staff_view": True, "thread_back": back,
    })


@permission_required("parent.portal.view")
def parent_profile_requests(request):
    parent = require_parent(request)
    previous = ParentProfileChangeRequest.objects.filter(school_id=request.school.pk, parent_id=parent.pk)
    pending = previous.filter(status="pending").exists()
    initial = {
        "phone": parent.phone, "alternative_phone": parent.alternative_phone,
        "email": parent.email, "address": parent.address,
    }
    form = ParentProfileChangeForm(request.POST or None, initial=initial)
    if request.method == "POST" and pending:
        messages.error(request, "Your previous profile request is awaiting school review.")
    elif request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if ParentProfileChangeRequest.objects.select_for_update().filter(
                school_id=request.school.pk, parent_id=parent.pk, status="pending",
            ).exists():
                messages.error(request, "An existing request is pending review.")
            else:
                change = form.save(commit=False)
                change.parent = parent
                change.save()
                messages.success(request, "Your updates were submitted for school approval.")
                return redirect("parent_profile_requests")
    return render(request, "accounts/phase9_parent_profile.html", {
        "parent": parent, "form": form, "requests": previous, "pending": pending,
    })


@permission_required("parent.portal.view")
def parent_leave_requests(request):
    parent = require_parent(request)
    form = ParentLeaveForm(request.POST or None, parent=parent)
    if request.method == "POST" and form.is_valid():
        ParentLeaveRequest.objects.create(
            school_id=request.school.pk, parent=parent,
            student=form.cleaned_data["student"], start_date=form.cleaned_data["start_date"],
            end_date=form.cleaned_data["end_date"], reason=form.cleaned_data["reason"],
        )
        messages.success(request, "Leave request submitted for school review.")
        return redirect("parent_leave_requests")
    return render(request, "accounts/phase9_parent_leave.html", {
        "form": form, "requests": ParentLeaveRequest.objects.filter(
            school_id=request.school.pk, parent_id=parent.pk,
        ).select_related("student"),
    })


@permission_required("parents.manage")
def staff_parent_requests(request):
    kind = request.GET.get("type", "all").strip()
    if kind not in ("all", "profile", "leave"):
        kind = "all"
    status = request.GET.get("status", "all").strip()
    if status not in ("all", "pending", "approved", "rejected", "reviewed"):
        status = "all"
    query = request.GET.get("q", "").strip()[:100]
    base_profile = ParentProfileChangeRequest.objects.filter(school_id=request.school.pk)
    base_leave = ParentLeaveRequest.objects.filter(school_id=request.school.pk)
    profile_qs = base_profile
    leave_qs = base_leave
    if query:
        matching_children = Student.objects.filter(
            school_id=request.school.pk, parent_guardian_id=OuterRef("parent_id"),
        ).filter(
            Q(first_name__icontains=query) | Q(last_name__icontains=query)
            | Q(admission_number__icontains=query)
            | Q(class_level__name__icontains=query) | Q(stream__name__icontains=query),
        )
        profile_qs = profile_qs.annotate(matching_child=Exists(matching_children)).filter(
            Q(parent__full_name__icontains=query) | Q(parent__phone__icontains=query)
            | Q(phone__icontains=query) | Q(email__icontains=query) | Q(matching_child=True),
        )
        leave_qs = leave_qs.filter(
            Q(parent__full_name__icontains=query) | Q(parent__phone__icontains=query)
            | Q(student__first_name__icontains=query) | Q(student__last_name__icontains=query)
            | Q(student__admission_number__icontains=query)
            | Q(student__class_level__name__icontains=query)
            | Q(student__stream__name__icontains=query)
            | Q(reason__icontains=query),
        )
    if status == "reviewed":
        profile_qs = profile_qs.exclude(status="pending")
        leave_qs = leave_qs.exclude(status="pending")
    elif status != "all":
        profile_qs = profile_qs.filter(status=status)
        leave_qs = leave_qs.filter(status=status)

    # A database-level union keeps a combined queue paginated even with thousands
    # of records; fetch full detail only for the fifteen IDs on the current page.
    def summary_rows(qs, label):
        return qs.order_by().annotate(
            request_kind=Value(label, output_field=CharField()),
            review_priority=Case(When(status="pending", then=Value(0)),
                                 default=Value(1), output_field=IntegerField()),
        ).values("pk", "request_kind", "submitted_at", "review_priority")

    if kind == "profile":
        summaries = summary_rows(profile_qs, "profile")
    elif kind == "leave":
        summaries = summary_rows(leave_qs, "leave")
    else:
        summaries = summary_rows(profile_qs, "profile").union(summary_rows(leave_qs, "leave"), all=True)
    paginated = Paginator(
        summaries.order_by("review_priority", "-submitted_at", "-pk", "request_kind"), 15,
    ).get_page(request.GET.get("page"))
    rows = list(paginated.object_list)
    profile_ids = [row["pk"] for row in rows if row["request_kind"] == "profile"]
    leave_ids = [row["pk"] for row in rows if row["request_kind"] == "leave"]
    profiles = {
        item.pk: item for item in base_profile.filter(pk__in=profile_ids).select_related("parent", "reviewed_by")
    }
    leaves = {
        item.pk: item for item in base_leave.filter(pk__in=leave_ids).select_related(
            "parent", "student__class_level", "student__stream", "reviewed_by",
        )
    }
    parent_ids = {item.parent_id for item in profiles.values()}
    children_by_parent = {}
    if parent_ids:
        for student in Student.objects.filter(
            school_id=request.school.pk, parent_guardian_id__in=parent_ids,
        ).select_related("class_level", "stream").order_by("first_name", "pk"):
            children_by_parent.setdefault(student.parent_guardian_id, []).append(student)
    for profile in profiles.values():
        profile.school_children = children_by_parent.get(profile.parent_id, [])
    entries = []
    for row in rows:
        record = (profiles if row["request_kind"] == "profile" else leaves).get(row["pk"])
        if record is not None:
            entries.append({"kind": row["request_kind"], "record": record})
    pending_profiles = base_profile.filter(status="pending").count()
    pending_leaves = base_leave.filter(status="pending").count()
    total_requests = base_profile.count() + base_leave.count()
    return render(request, "accounts/phase9_staff_requests.html", {
        "kind": kind, "status": status, "query": query, "page_obj": paginated,
        "entries": entries,
        "profile_pending": pending_profiles,
        "leave_pending": pending_leaves,
        "requests_pending": pending_profiles + pending_leaves,
        "requests_total": total_requests,
        "requests_reviewed": total_requests - pending_profiles - pending_leaves,
    })


def _request_queue_redirect(request):
    """Return to filtered queue only through a validated local path."""
    back = request.POST.get("next", "")
    canonical = reverse("staff_parent_requests")
    if (back.startswith(canonical + "?") or back == canonical) and url_has_allowed_host_and_scheme(
        back, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return redirect(back)
    return redirect("staff_parent_requests")


@permission_required("parents.manage")
@require_POST
def staff_review_profile_request(request, pk):
    form = StaffRequestReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please choose a valid review decision.")
        return _request_queue_redirect(request)
    with transaction.atomic():
        change = get_object_or_404(ParentProfileChangeRequest.objects.select_for_update().filter(
            school_id=request.school.pk, status="pending",
        ), pk=pk)
        decision = form.cleaned_data["decision"]
        if decision == "approved":
            parent = get_object_or_404(ParentGuardian.objects.select_for_update().filter(
                school_id=request.school.pk,
            ), pk=change.parent_id)
            phone_changed = parent.phone != change.phone
            for name in ("phone", "alternative_phone", "email", "address"):
                setattr(parent, name, getattr(change, name))
            parent.save(update_fields=["phone", "alternative_phone", "email", "address"])
            if phone_changed:
                # Consent to message the old number does not authorize the new number.
                consent = ParentSMSConsent.objects.filter(
                    school_id=request.school.pk, parent_id=parent.pk,
                ).first()
                if consent:
                    consent.has_consented = False
                    consent.source = "Reconfirmation required after parent phone change"
                    consent.save(update_fields=["has_consented", "source", "updated_at"])
        change.status = decision
        change.review_note = form.cleaned_data["review_note"]
        change.reviewed_by = request.user
        change.reviewed_at = timezone.now()
        change.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at"])
    messages.success(request, "Profile request reviewed.")
    return _request_queue_redirect(request)


@permission_required("parents.manage")
@require_POST
def staff_review_leave_request(request, pk):
    form = StaffRequestReviewForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please choose a valid review decision.")
        return _request_queue_redirect(request)
    with transaction.atomic():
        leave = get_object_or_404(ParentLeaveRequest.objects.select_for_update().filter(
            school_id=request.school.pk, status="pending",
        ), pk=pk)
        leave.status = form.cleaned_data["decision"]
        leave.review_note = form.cleaned_data["review_note"]
        leave.reviewed_by = request.user
        leave.reviewed_at = timezone.now()
        leave.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at"])
    messages.success(request, "Leave request reviewed. Attendance records were not changed.")
    return _request_queue_redirect(request)


@permission_required("parent.portal.view")
def parent_homework(request):
    parent = require_parent(request)
    children = list(Student.objects.filter(school_id=request.school.pk, parent_guardian_id=parent.pk))
    assignments = Homework.objects.filter(
        school_id=request.school.pk, is_active=True, status__in=["published", "closed"],
    ).filter(homework_scope(children)).select_related(
        "class_level", "stream", "subject",
    ).order_by("-assigned_date", "-pk")[:100]
    return render(request, "accounts/phase9_parent_homework.html", {"assignments": assignments})


@permission_required("parent.portal.view")
def parent_homework_download(request, pk):
    parent = require_parent(request)
    children = list(Student.objects.filter(school_id=request.school.pk, parent_guardian_id=parent.pk))
    homework = get_object_or_404(Homework.objects.filter(
        school_id=request.school.pk, is_active=True, status__in=["published", "closed"],
    ).filter(homework_scope(children)), pk=pk)
    if not homework.attachment:
        raise Http404("Attachment not available")
    try:
        response = FileResponse(homework.attachment.open("rb"), as_attachment=True,
                                filename=Path(homework.attachment.name).name)
    except (OSError, ValueError):
        raise Http404("Attachment unavailable")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@permission_required("parent.portal.view")
def parent_calendar(request):
    parent = require_parent(request)
    class_ids = list(Student.objects.filter(
        school_id=request.school.pk, parent_guardian_id=parent.pk,
    ).values_list("class_level_id", flat=True))
    events = SchoolCalendarEvent.objects.filter(
        school_id=request.school.pk, is_published=True,
        end_date__gte=timezone.localdate() - timedelta(days=30),
    ).filter(Q(class_level__isnull=True) | Q(class_level_id__in=class_ids))[:100]
    return render(request, "accounts/phase9_parent_calendar.html", {"events": events})


@permission_required("parents.manage")
def staff_calendar(request):
    return render(request, "accounts/phase9_staff_calendar.html", {
        "events": SchoolCalendarEvent.objects.filter(school_id=request.school.pk)[:100],
    })


@permission_required("parents.manage")
def staff_calendar_edit(request, pk=None):
    event = get_object_or_404(SchoolCalendarEvent.objects.filter(
        school_id=request.school.pk,
    ), pk=pk) if pk is not None else None
    form = SchoolCalendarEventForm(request.POST or None, instance=event)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        if item.pk is None:
            item.created_by = request.user
        item.save()
        messages.success(request, "Calendar event saved. Only published events are shown to parents.")
        return redirect("staff_calendar")
    return render(request, "accounts/phase9_calendar_form.html", {"form": form})


@permission_required("parent.portal.view")
@require_POST
def parent_notifications_mark_read(request):
    parent = require_parent(request)
    for item in parent_summary(parent)["notifications"]:
        ParentNotificationRead.objects.get_or_create(
            school_id=request.school.pk, parent_id=parent.pk,
            notification_key=item["key"],
        )
    return redirect("parent_notifications")


@permission_required("parent.results.view")
def parent_report_card_pdf(request, student_id, exam_id):
    """Generate one school's *published* child report, never draft marks."""
    from reportlab.lib import colors
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    parent = require_parent(request)
    student = child_for_parent(request, parent, student_id)
    exam = get_object_or_404(Exam.objects.filter(
        school_id=request.school.pk, pk=exam_id,
        class_level_id=student.class_level_id, status="published", is_active=True,
    ))
    results = list(ExamResult.objects.filter(
        school_id=request.school.pk, student_id=student.pk,
        exam_id=exam.pk, exam__school_id=request.school.pk,
    ).select_related("subject").order_by("subject__name"))
    if not results:
        raise Http404("Published report not found")

    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=(595, 842), pageCompression=1)
    school = request.school
    navy = colors.HexColor("#173858")
    yellow = colors.HexColor("#f2c14e")

    def safe(value, length=70):
        return str(value or "").encode("latin-1", "replace").decode("latin-1")[:length]

    def heading():
        pdf.setFillColor(navy)
        pdf.rect(0, 742, 595, 100, fill=1, stroke=0)
        pdf.setFillColor(yellow)
        pdf.rect(0, 735, 595, 7, fill=1, stroke=0)
        logo_width = 0
        if school.logo:
            try:
                school.logo.open("rb")
                pdf.drawImage(ImageReader(school.logo.file), 32, 759, 64, 64, preserveAspectRatio=True, mask="auto")
                logo_width = 78
            except (OSError, ValueError, TypeError):
                pass
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 17)
        pdf.drawString(32 + logo_width, 795, safe(school.name.upper(), 38))
        pdf.setFont("Helvetica", 9)
        pdf.drawString(32 + logo_width, 778, safe(school.motto or school.address or "SCHOOL LINK ACADEMY", 75))
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(32 + logo_width, 760, "PUBLISHED EXAMINATION REPORT CARD")

    heading()
    pdf.setFillColor(navy)
    pdf.setFont("Helvetica-Bold", 12)
    pdf.drawString(33, 701, safe(student.full_name, 58))
    pdf.setFont("Helvetica", 10)
    pdf.drawString(33, 683, f"Admission: {safe(student.admission_number, 26)}")
    pdf.drawString(310, 683, f"Class: {safe(student.class_level.name, 30)}")
    pdf.drawString(33, 665, f"Exam: {safe(exam.name, 58)}")
    pdf.drawString(310, 665, f"Date: {exam.start_date:%d %b %Y}")

    def table_header(y):
        pdf.setFillColor(navy)
        pdf.roundRect(32, y - 4, 531, 25, 4, fill=1, stroke=0)
        pdf.setFillColor(colors.white)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(44, y + 5, "SUBJECT")
        pdf.drawRightString(432, y + 5, "MARKS")
        pdf.drawRightString(489, y + 5, "GRADE")
        pdf.drawRightString(549, y + 5, "POINTS")

    y = 617
    table_header(y)
    y -= 29
    total_marks = 0
    for index, item in enumerate(results):
        if y < 85:
            pdf.setFillColor(colors.HexColor("#6b778b"))
            pdf.setFont("Helvetica", 8)
            pdf.drawString(33, 32, "Generated by School Link Academy - for the linked parent only")
            pdf.showPage()
            heading()
            y = 704
            table_header(y)
            y -= 29
        if index % 2 == 0:
            pdf.setFillColor(colors.HexColor("#f2f5f8"))
            pdf.rect(32, y - 6, 531, 24, fill=1, stroke=0)
        pdf.setFillColor(navy)
        pdf.setFont("Helvetica", 10)
        pdf.drawString(44, y + 2, safe(item.subject.name, 45))
        pdf.drawRightString(432, y + 2, f"{item.marks:g}")
        pdf.drawRightString(489, y + 2, safe(item.grade, 5))
        pdf.drawRightString(549, y + 2, f"{item.points:g}")
        total_marks += item.marks
        y -= 28
    if y < 110:
        pdf.showPage()
        heading()
        y = 695
    pdf.setFillColor(navy)
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(44, y - 17, f"Subjects: {len(results)}")
    pdf.drawRightString(549, y - 17, f"Average marks: {total_marks / len(results):.1f}")
    pdf.setFont("Helvetica", 8)
    pdf.setFillColor(colors.HexColor("#6b778b"))
    pdf.drawString(33, 32, "Generated by School Link Academy - for the linked parent only")
    pdf.save()
    response = HttpResponse(output.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="report-{student.pk}-{exam.pk}.pdf"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
