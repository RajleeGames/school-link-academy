"""Private school support and the WorldLink support desk.

Requests are stored inside School Link. No email, WhatsApp or SMS is sent
without a separately approved delivery integration.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.permissions import user_has_permission

from .forms import (
    PlatformSupportContactForm, SchoolSupportReplyForm, SchoolSupportTicketForm,
)
from .models import PlatformSupportContact, SchoolSupportReply, SchoolSupportTicket


platform_only = user_passes_test(
    lambda user: user.is_authenticated and user.is_active and user.is_superuser,
    login_url="login",
)


def _school_support_allowed(request):
    return bool(
        getattr(request, "school", None) is not None
        and user_has_permission(request.user, "school.profile.view")
    )


@login_required
def school_help_center(request):
    if not _school_support_allowed(request):
        return HttpResponseForbidden(_("School administrators and head teachers only."))
    tickets = (SchoolSupportTicket.objects.filter(school=request.school)
               .select_related("created_by").order_by("-updated_at", "-pk")[:80])
    return render(request, "schools/help_center.html", {
        "tickets": tickets,
        "contact": PlatformSupportContact.objects.order_by("pk").first(),
    })


@login_required
def school_help_new(request):
    if not _school_support_allowed(request):
        return HttpResponseForbidden(_("School administrators and head teachers only."))
    form = SchoolSupportTicketForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        ticket = form.save(commit=False)
        ticket.school = request.school  # Never trust a school ID in form data.
        ticket.created_by = request.user
        ticket.save()
        messages.success(request, _("Your request has been saved for School Link support."))
        return redirect("school_help_detail", pk=ticket.pk)
    return render(request, "schools/help_form.html", {"form": form})


@login_required
def school_help_detail(request, pk):
    if not _school_support_allowed(request):
        return HttpResponseForbidden(_("School administrators and head teachers only."))
    ticket = get_object_or_404(
        SchoolSupportTicket.objects.select_related("school", "created_by"),
        pk=pk, school=request.school,
    )
    form = SchoolSupportReplyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            SchoolSupportReply.objects.create(
                ticket=ticket, author=request.user, message=form.cleaned_data["message"],
                from_worldlink=False,
            )
            ticket.save(update_fields=["updated_at"])
        messages.success(request, _("Reply saved. School Link can read it in the support inbox."))
        return redirect("school_help_detail", pk=ticket.pk)
    return render(request, "schools/help_detail.html", {
        "ticket": ticket,
        "replies": ticket.replies.select_related("author"),
        "form": form,
        "platform_mode": False,
    })


@platform_only
def platform_support_inbox(request):
    status = request.GET.get("status", "open")
    if status not in ("open", "in_progress", "resolved", "closed", "all"):
        status = "open"
    query = request.GET.get("q", "").strip()[:120]
    school_raw = request.GET.get("school", "").strip()
    school_id = int(school_raw) if school_raw.isascii() and school_raw.isdigit() and len(school_raw) <= 12 else None
    tickets = SchoolSupportTicket.objects.select_related("school", "created_by")
    if school_id is not None:
        tickets = tickets.filter(school_id=school_id)
    if status != "all":
        tickets = tickets.filter(status=status)
    if query:
        tickets = tickets.filter(
            Q(school__name__icontains=query) |
            Q(subject__icontains=query) |
            Q(description__icontains=query)
        )
    from django.core.paginator import Paginator

    return render(request, "schools/platform_support_inbox.html", {
        "tickets": Paginator(tickets.order_by("-updated_at", "-pk"), 30).get_page(request.GET.get("page")),
        "status": status,
        "query": query,
        "school_filter_id": school_id,
        "open_count": SchoolSupportTicket.objects.filter(status="open").count(),
        "in_progress_count": SchoolSupportTicket.objects.filter(status="in_progress").count(),
    })


@platform_only
def platform_support_detail(request, pk):
    ticket = get_object_or_404(
        SchoolSupportTicket.objects.select_related("school", "created_by"), pk=pk,
    )
    form = SchoolSupportReplyForm(request.POST or None)
    if request.method == "POST":
        action = request.POST.get("action", "reply")
        if action == "status":
            new_status = request.POST.get("status")
            if new_status not in dict(SchoolSupportTicket.STATUS_CHOICES):
                return HttpResponseForbidden(_("Invalid support request status."))
            ticket.status = new_status
            ticket.save(update_fields=["status", "updated_at"])
            messages.success(request, _("Request status updated."))
            return redirect("platform_support_detail", pk=ticket.pk)
        if action != "reply":
            return HttpResponseForbidden(_("Invalid support action."))
        if form.is_valid():
            with transaction.atomic():
                SchoolSupportReply.objects.create(
                    ticket=ticket, author=request.user,
                    message=form.cleaned_data["message"], from_worldlink=True,
                )
                if ticket.status == "open":
                    ticket.status = "in_progress"
                    ticket.save(update_fields=["status", "updated_at"])
                else:
                    ticket.save(update_fields=["updated_at"])
            messages.success(request, _("Your reply is visible to this school."))
            return redirect("platform_support_detail", pk=ticket.pk)
    return render(request, "schools/help_detail.html", {
        "ticket": ticket, "replies": ticket.replies.select_related("author"),
        "form": form, "platform_mode": True,
    })


@platform_only
def platform_support_settings(request):
    # Opening a settings page must not write to the database.
    contact = PlatformSupportContact.objects.filter(pk=1).first() or PlatformSupportContact(pk=1)
    form = PlatformSupportContactForm(request.POST or None, instance=contact)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("School Link support details updated."))
        return redirect("platform_support_settings")
    return render(request, "schools/platform_support_settings.html", {"form": form})
