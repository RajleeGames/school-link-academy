from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _
from schools.tenancy import SchoolScopedModel


class SchoolSMSConfiguration(models.Model):
    """School-owned sender request; only WorldLink may approve the sender."""

    school = models.OneToOneField("schools.SchoolProfile", on_delete=models.PROTECT, related_name="sms_configuration")
    requested_sender = models.CharField(max_length=11, blank=True)
    approved_sender = models.CharField(max_length=11, blank=True)
    is_sender_approved = models.BooleanField(default=False)
    sending_enabled = models.BooleanField(default=False)
    available_credits = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        from .services import valid_sender_name

        for field in ("requested_sender", "approved_sender"):
            value = getattr(self, field)
            if value and not valid_sender_name(value):
                raise ValidationError({field: "Sender must be 3–11 letters, digits or spaces."})
        if self.sending_enabled and not (self.is_sender_approved and self.approved_sender):
            raise ValidationError("Sending requires an approved sender name.")

    def __str__(self):
        return f"SMS configuration: {self.school}"


class SchoolSMSCreditMovement(models.Model):
    """Immutable audit entry for WorldLink allocations and central SMS usage."""

    school = models.ForeignKey("schools.SchoolProfile", on_delete=models.PROTECT)
    amount = models.IntegerField()
    reason = models.CharField(max_length=160)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                    null=True, blank=True)
    recipient = models.OneToOneField("SMSRecipient", on_delete=models.PROTECT,
                                    null=True, blank=True)
    reference = models.CharField(max_length=64, unique=True, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SchoolSMSDispatchLog(models.Model):
    """Private, code-free submission audit for school-triggered identity SMS.

    Phone numbers, message bodies and OTPs must never enter this table.
    The platform dashboard may read it; school users cannot query it.
    """

    PARENT_ACTIVATION = "parent_activation"
    ACCOUNT_SECURITY = "account_security"
    STATUS_PENDING = "pending"
    STATUS_SUBMITTED = "submitted"
    STATUS_REJECTED = "rejected"
    STATUS_UNKNOWN = "unknown"
    STATUS_BLOCKED = "blocked"

    school = models.ForeignKey("schools.SchoolProfile", on_delete=models.PROTECT, related_name="sms_dispatch_logs")
    kind = models.CharField(max_length=32, default=PARENT_ACTIVATION)
    status = models.CharField(max_length=12, default=STATUS_PENDING, choices=[
        (STATUS_PENDING, "Pending"),
        (STATUS_SUBMITTED, "Submitted"),
        (STATUS_REJECTED, "Rejected"),
        (STATUS_UNKNOWN, "Unknown"),
        (STATUS_BLOCKED, "Blocked"),
    ])
    phone_last4 = models.CharField(max_length=4, blank=True)
    estimated_credits = models.PositiveIntegerField(default=0)
    movement = models.OneToOneField(SchoolSMSCreditMovement, on_delete=models.PROTECT, null=True, blank=True)
    provider_reference = models.CharField(max_length=160, blank=True)
    error_code = models.CharField(max_length=32, blank=True)
    error_summary = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["school", "-created_at"], name="sl_sms_school_date_idx")]


class ParentSMSConsent(SchoolScopedModel):
    """Explicit, auditable permission to contact a parent by SMS."""

    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT, related_name="sms_consents")
    has_consented = models.BooleanField(default=False)
    source = models.CharField(max_length=160, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["school", "parent"], name="sl_sms_unique_parent_consent")]


class SMSTemplate(SchoolScopedModel):
    title = models.CharField(max_length=120)
    body = models.TextField(max_length=480)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class SMSCampaign(SchoolScopedModel):
    DRAFT = "draft"
    QUEUED = "queued"
    PAUSED = "paused"
    COMPLETED = "completed"
    STATUS = [(DRAFT, _("Draft")), (QUEUED, _("Queued")), (PAUSED, _("Paused")), (COMPLETED, _("Completed"))]
    AUDIENCE = [
        ("contacts", _("All school parents / guardians")),
        ("all", _("All active students' parents")),
        ("class", _("Selected class")),
        ("automatic", _("School automation")),
    ]

    name = models.CharField(max_length=140)
    body = models.TextField(max_length=480)
    audience = models.CharField(max_length=10, choices=AUDIENCE, default="contacts")
    class_level = models.ForeignKey("academics.ClassLevel", on_delete=models.PROTECT, null=True, blank=True)
    automation_rule = models.ForeignKey("SMSAutomationRule", on_delete=models.PROTECT, null=True, blank=True)
    automation_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default=DRAFT)
    sender_snapshot = models.CharField(max_length=11, blank=True)
    development_only = models.BooleanField(default=False, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    queued_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(
            fields=["school", "automation_rule", "automation_date"],
            name="sl_sms_unique_automation_batch",
        )]

    def __str__(self):
        return self.name


class SMSRecipient(SchoolScopedModel):
    QUEUED = "queued"
    SENDING = "sending"
    SUBMITTED = "submitted"
    FAILED = "failed"
    UNKNOWN = "unknown"
    SKIPPED = "skipped"
    STATUS = [(QUEUED, _("Queued")), (SENDING, _("Sending")), (SUBMITTED, _("Submitted")),
              (FAILED, _("Failed")), (UNKNOWN, _("Uncertain")), (SKIPPED, _("Skipped"))]

    campaign = models.ForeignKey(SMSCampaign, on_delete=models.PROTECT, related_name="recipients")
    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT, related_name="sms_recipients")
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="sms_recipients", null=True, blank=True)
    phone = models.CharField(max_length=16)
    body = models.TextField(max_length=480)
    status = models.CharField(max_length=12, choices=STATUS, default=QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    provider_reference = models.CharField(max_length=160, blank=True)
    error = models.CharField(max_length=240, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["campaign", "phone"], name="sl_sms_unique_number_per_campaign")]
        ordering = ["id"]

    def __str__(self):
        return f"{self.phone} ({self.status})"


class SMSAutomationRule(SchoolScopedModel):
    """Opt-in school notification rule. Rules are initially switched OFF."""

    ABSENT = "student_absent"
    FEE_DUE = "fee_due"
    RESULT_PUBLISHED = "result_published"
    EVENT_CHOICES = [
        (ABSENT, _("Student absence")),
        (FEE_DUE, _("Fee due reminder")),
        (RESULT_PUBLISHED, _("Published exam results")),
    ]

    event_key = models.CharField(max_length=30, choices=EVENT_CHOICES)
    is_enabled = models.BooleanField(default=False)
    body = models.TextField(max_length=480)
    days_before_due = models.PositiveSmallIntegerField(default=3)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["school", "event_key"], name="sl_sms_unique_school_rule",
        )]

    def __str__(self):
        return self.get_event_key_display()


class SMSAutomationEvent(SchoolScopedModel):
    """Exactly one queued record for each school event and parent."""

    rule = models.ForeignKey(SMSAutomationRule, on_delete=models.PROTECT)
    source_id = models.PositiveBigIntegerField()
    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT)
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT)
    campaign = models.ForeignKey(SMSCampaign, on_delete=models.PROTECT, related_name="automation_events")
    recipient = models.ForeignKey(SMSRecipient, on_delete=models.PROTECT, related_name="automation_events")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["school", "rule", "source_id", "parent"],
            name="sl_sms_unique_notification_event",
        )]
