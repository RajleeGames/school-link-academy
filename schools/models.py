import re

from django.db import models
from django.utils.translation import gettext_lazy as _


class SchoolProfile(models.Model):
    SCHOOL_TYPE_CHOICES = [
        ("primary", "Primary School"),
        ("secondary", "Secondary School"),
        ("both", "Primary & Secondary"),
    ]

    SCHOOL_MODE_CHOICES = [
        ("day", "Day School"),
        ("boarding", "Boarding School"),
        ("both", "Day & Boarding"),
    ]

    name = models.CharField(max_length=200)
    short_name = models.CharField(max_length=80, blank=True)
    motto = models.CharField(max_length=255, blank=True)
    registration_number = models.CharField(max_length=100, blank=True)

    school_type = models.CharField(
        max_length=20,
        choices=SCHOOL_TYPE_CHOICES,
        default="both"
    )
    school_mode = models.CharField(
        max_length=20,
        choices=SCHOOL_MODE_CHOICES,
        default="day"
    )

    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    address = models.TextField(blank=True)

    logo = models.ImageField(upload_to="schools/logos/", blank=True, null=True)

    currency = models.CharField(max_length=10, default="TZS")
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "School Profile"
        verbose_name_plural = "School Profile"

    def __str__(self):
        return self.name


class SchoolBranch(models.Model):
    # Nullable for a safe, additive migration of legacy databases.
    school = models.ForeignKey(
        SchoolProfile, on_delete=models.PROTECT, related_name="branches",
        null=True, blank=True,
    )
    name = models.CharField(max_length=150)
    code = models.CharField(max_length=50)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    manager_name = models.CharField(max_length=120, blank=True)
    is_main_branch = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["school", "code"], name="sl_unique_branch_code_per_school")]

    def save(self, *args, **kwargs):
        from .platform_services import validate_capacity_activation

        validate_capacity_activation(self, "branch", True)
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.code})"


class SystemSetting(models.Model):
    school = models.ForeignKey(
        SchoolProfile, on_delete=models.PROTECT, related_name="system_settings",
        null=True, blank=True,
    )
    ATTENDANCE_MODE_CHOICES = [
        ("manual", "Manual Attendance"),
        ("biometric", "Biometric Attendance"),
        ("both", "Manual & Biometric"),
    ]

    default_currency = models.CharField(max_length=10, default="TZS")
    academic_year_auto_create = models.BooleanField(default=False)
    enable_sms_notifications = models.BooleanField(default=False)
    enable_email_notifications = models.BooleanField(default=False)
    enable_parent_portal = models.BooleanField(default=False)
    enable_student_portal = models.BooleanField(default=False)

    attendance_mode = models.CharField(
        max_length=20,
        choices=ATTENDANCE_MODE_CHOICES,
        default="manual"
    )

    receipt_prefix = models.CharField(max_length=30, default="RCPT")
    invoice_prefix = models.CharField(max_length=30, default="INV")
    admission_prefix = models.CharField(max_length=30, default="SLA")

    low_stock_alert_level = models.PositiveIntegerField(default=5)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "System Setting"
        verbose_name_plural = "System Settings"

    def __str__(self):
        return "System Settings"


class SubscriptionPlan(models.Model):
    """WorldLink-owned plan catalog; no payment is collected by these fields."""

    code = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=100)
    monthly_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    requires_quote = models.BooleanField(default=False, help_text="Show Request Quotation instead of a fixed public price.")
    # Two free months on a 12-month commitment, configurable per plan.
    annual_discount_months = models.PositiveSmallIntegerField(default=2)
    student_limit = models.PositiveIntegerField(null=True, blank=True)
    staff_limit = models.PositiveIntegerField(null=True, blank=True)
    branch_limit = models.PositiveIntegerField(null=True, blank=True)
    description = models.CharField(max_length=240, blank=True)
    includes_parent_sms = models.BooleanField(default=False)
    includes_advanced_reports = models.BooleanField(default=False)
    includes_homework = models.BooleanField(default=True)
    includes_library = models.BooleanField(default=True)
    includes_inventory = models.BooleanField(default=True)
    includes_hostel = models.BooleanField(default=True)
    includes_transport = models.BooleanField(default=True)
    includes_discipline = models.BooleanField(default=True)
    includes_payroll = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

    @property
    def annual_price(self):
        from decimal import Decimal
        return self.monthly_price * Decimal(12 - self.annual_discount_months)

    @property
    def annual_savings(self):
        from decimal import Decimal
        return self.monthly_price * Decimal(self.annual_discount_months)

    def __str__(self):
        return self.name


class SchoolSubscription(models.Model):
    STATUS_CHOICES = [
        ("trial", "Trial"), ("active", "Active"),
        ("past_due", "Past due"), ("cancelled", "Cancelled"),
        ("expired", "Expired"), ("replaced", "Replaced by renewal"),
    ]
    BILLING_CYCLES = [("monthly", "Monthly"), ("annual", "Annual")]

    school = models.ForeignKey(SchoolProfile, on_delete=models.PROTECT, related_name="subscriptions")
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT)
    billing_cycle = models.CharField(max_length=10, choices=BILLING_CYCLES, default="monthly")
    # Snapshot the agreed quote. Editing future plan prices must not rewrite history.
    quoted_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # Legacy contracts remain untouched until a platform administrator opts
    # them in; new assignments activate this through the Control Center.
    enforce_plan_features = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="trial")
    starts_on = models.DateField()
    ends_on = models.DateField(null=True, blank=True)
    grace_days = models.PositiveSmallIntegerField(default=7)
    notes = models.CharField(max_length=240, blank=True)
    created_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.school} · {self.plan} ({self.get_status_display()})"


class SchoolSubscriptionPayment(models.Model):
    """Manually recorded subscription payment; no gateway collection or receipt forgery."""

    school = models.ForeignKey(SchoolProfile, on_delete=models.PROTECT, related_name="subscription_payments")
    subscription = models.ForeignKey(SchoolSubscription, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    paid_on = models.DateField()
    method = models.CharField(max_length=30, choices=[
        ("bank", "Bank transfer"), ("mobile", "Mobile money"), ("cash", "Cash"),
        ("other", "Other"),
    ])
    reference = models.CharField(max_length=100)
    notes = models.CharField(max_length=240, blank=True)
    recorded_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_on", "-pk"]
        constraints = [models.UniqueConstraint(fields=["school", "reference"], name="sl_unique_school_subscription_receipt")]

    def __str__(self):
        return f"{self.school}: {self.amount} ({self.reference})"

    def save(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        if self.subscription_id and self.school_id:
            owning_school = SchoolSubscription.objects.filter(pk=self.subscription_id).values_list("school_id", flat=True).first()
            if owning_school != self.school_id:
                raise ValidationError("Subscription and payment must belong to the same school.")
        super().save(*args, **kwargs)


class SchoolApplication(models.Model):
    """Public request only; no active account until a WorldLink superuser approves."""

    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"
    STATUS = [(PENDING, "Pending"), (APPROVED, "Approved"), (DECLINED, "Declined")]

    school_name = models.CharField(max_length=200)
    short_name = models.CharField(max_length=80, blank=True)
    school_type = models.CharField(max_length=20, choices=SchoolProfile.SCHOOL_TYPE_CHOICES)
    school_mode = models.CharField(max_length=20, choices=SchoolProfile.SCHOOL_MODE_CHOICES)
    school_email = models.EmailField()
    contact_name = models.CharField(max_length=160)
    contact_email = models.EmailField()
    contact_phone = models.CharField(max_length=30)
    requested_username = models.CharField(max_length=150)
    region = models.CharField(max_length=100, blank=True)
    district = models.CharField(max_length=100, blank=True)
    registration_number = models.CharField(max_length=100, blank=True)
    estimated_students = models.PositiveIntegerField(null=True, blank=True)
    applicant_role = models.CharField(max_length=80, blank=True)
    preferred_plan = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default=PENDING)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True)
    linked_school = models.ForeignKey(SchoolProfile, on_delete=models.PROTECT, null=True, blank=True)
    linked_administrator = models.ForeignKey("auth.User", on_delete=models.PROTECT, null=True, blank=True,
                                             related_name="approved_school_applications")
    review_note = models.CharField(max_length=240, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.school_name} · {self.get_status_display()}"


class PlatformNotification(models.Model):
    """WorldLink-owned application delivery queue, never a tenant SMS campaign.

    No invitation tokens or OTPs are stored in this table.  The worker builds
    an invitation from the approved user immediately before sending.
    """

    EMAIL = "email"
    SMS = "sms"
    CHANNELS = [(EMAIL, "Email"), (SMS, "SMS")]
    RECEIVED = "received"
    APPROVED = "approved"
    DECLINED = "declined"
    EVENTS = [(RECEIVED, "Application received"), (APPROVED, "Approved"), (DECLINED, "Declined")]
    QUEUED = "queued"
    SENDING = "sending"
    SUBMITTED = "submitted"
    UNKNOWN = "unknown"
    FAILED = "failed"
    STATUSES = [(QUEUED, "Queued"), (SENDING, "Sending"), (SUBMITTED, "Submitted"),
                (UNKNOWN, "Delivery uncertain"), (FAILED, "Failed")]

    application = models.ForeignKey(SchoolApplication, on_delete=models.PROTECT,
                                    related_name="platform_notifications")
    channel = models.CharField(max_length=6, choices=CHANNELS)
    event = models.CharField(max_length=12, choices=EVENTS)
    destination = models.CharField(max_length=254)
    status = models.CharField(max_length=12, choices=STATUSES, default=QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    provider_reference = models.CharField(max_length=160, blank=True)
    error = models.CharField(max_length=180, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [models.UniqueConstraint(
            fields=["application", "channel", "event"],
            name="sl_one_platform_notice_per_event_channel",
        )]


class PlatformSupportContact(models.Model):
    """One WorldLink-owned directory entry, editable only in Control Center."""

    phone = models.CharField(max_length=40, blank=True)
    whatsapp = models.CharField(max_length=40, blank=True)
    email = models.EmailField(blank=True)
    opening_hours = models.CharField(max_length=160, blank=True)
    note = models.CharField(max_length=240, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "School Link support contacts"

    @property
    def whatsapp_url(self):
        """Only a validated international phone number may enter this link."""
        number = re.sub(r"\D", "", self.whatsapp)
        return f"https://wa.me/{number}" if self.whatsapp.strip().startswith("+") and 8 <= len(number) <= 15 else ""


class SchoolSupportTicket(models.Model):
    """School-to-WorldLink support request; never shared across tenants."""

    CATEGORY_CHOICES = [
        ("subscription", _("Subscription / renewal")),
        ("payment", _("Payment / invoice")),
        ("access", _("Sign-in / permissions")),
        ("technical", _("Technical problem")),
        ("feature", _("Feature request")),
        ("other", _("Other")),
    ]
    STATUS_CHOICES = [
        ("open", _("Open")),
        ("in_progress", _("In progress")),
        ("resolved", _("Resolved")),
        ("closed", _("Closed")),
    ]

    school = models.ForeignKey(SchoolProfile, on_delete=models.PROTECT, related_name="support_tickets")
    created_by = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, related_name="school_support_tickets")
    category = models.CharField(max_length=24, choices=CATEGORY_CHOICES)
    subject = models.CharField(max_length=160)
    description = models.TextField(max_length=3000)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="open")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]
        indexes = [models.Index(fields=["school", "-updated_at"], name="sl_support_school_recent")]

    def __str__(self):
        return f"#{self.pk} · {self.school} · {self.subject}"


class SchoolSupportReply(models.Model):
    ticket = models.ForeignKey(SchoolSupportTicket, on_delete=models.CASCADE, related_name="replies")
    author = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True)
    from_worldlink = models.BooleanField(default=False)
    message = models.TextField(max_length=3000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
