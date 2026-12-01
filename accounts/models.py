from django.contrib.auth.models import User
from django.db import models
from schools.models import SchoolProfile
from schools.tenancy import SchoolScopedModel
from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.core.exceptions import ValidationError


class UserProfile(models.Model):
    ROLE_CHOICES = [
        ("admin", "Administrator"),
        ("head_teacher", "Head Teacher"),
        ("academic_master", "Academic Master"),
        ("secretary", "Secretary / Receptionist"),
        ("cashier", "Cashier"),
        ("accountant", "Accountant / Bursar"),
        ("teacher", "Teacher"),
        ("librarian", "Librarian"),
        ("hostel_manager", "Hostel Manager"),
        ("transport_manager", "Transport Manager"),
        ("stock_keeper", "Stock Keeper"),
        ("parent", "Parent / Guardian"),
        ("support_staff", "Support Staff"),
    ]

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="account_profile"
    )

    role = models.CharField(
        max_length=40,
        choices=ROLE_CHOICES,
        default="support_staff"
    )

    phone = models.CharField(max_length=30, blank=True)
    must_change_password = models.BooleanField(default=False)
    is_active_profile = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__username"]

    def __str__(self):
        return f"{self.user.username} - {self.get_role_display()}"

    @property
    def is_admin_role(self):
        return self.role == "admin"

    @property
    def is_parent_role(self):
        return self.role == "parent"

    @property
    def is_teacher_role(self):
        return self.role == "teacher"

    @property
    def is_finance_role(self):
        return self.role in ["cashier", "accountant"]

    @property
    def is_operations_role(self):
        return self.role in [
            "librarian",
            "hostel_manager",
            "transport_manager",
            "stock_keeper",
        ]


class SchoolMembership(models.Model):
    """Authorized school and role for a user; operational rows are school-scoped."""

    school = models.ForeignKey(SchoolProfile, on_delete=models.PROTECT, related_name="memberships")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="school_memberships")
    role = models.CharField(max_length=40, choices=UserProfile.ROLE_CHOICES, default="support_staff")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["school", "user"], name="unique_school_membership")]

    def __str__(self):
        return f"{self.user.username} @ {self.school.name}"


class VerifiedLoginContact(models.Model):
    """A globally unique, *verified* way to sign in to an existing User.

    Parent contact numbers, emergency numbers and unverified profile details
    are deliberately NOT login identities.  Two guardians may share a contact
    telephone without accidentally sharing an authentication account.
    """

    PHONE = "phone"
    EMAIL = "email"
    KIND_CHOICES = [(PHONE, "Mobile phone"), (EMAIL, "Email address")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="verified_login_contacts")
    kind = models.CharField(max_length=8, choices=KIND_CHOICES)
    value = models.CharField(max_length=254)
    verified_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "value"], name="sl_login_contact_unique_value"),
            models.UniqueConstraint(fields=["user", "kind"], name="sl_login_contact_unique_user_kind"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} for user {self.user_id}"


class ContactVerificationChallenge(models.Model):
    """Short-lived, hashed one-time code; never store a plaintext OTP."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="contact_verification_challenges")
    kind = models.CharField(max_length=8, choices=VerifiedLoginContact.KIND_CHOICES)
    destination = models.CharField(max_length=254)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "kind"], name="sl_one_contact_challenge_per_kind")]


class ParentPortalNotice(SchoolScopedModel):
    """School-authorized bulletin. Blank student/class means all school parents."""

    title = models.CharField(max_length=150)
    body = models.TextField(max_length=1500)
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, null=True, blank=True)
    class_level = models.ForeignKey("academics.ClassLevel", on_delete=models.PROTECT, null=True, blank=True)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def clean(self):
        if self.student_id and self.class_level_id:
            raise ValidationError("Choose a student or class, not both.")

    def __str__(self):
        return self.title


class ParentPortalDocument(SchoolScopedModel):
    """Controlled document download; files are never shared through direct media URLs."""

    title = models.CharField(max_length=150)
    description = models.CharField(max_length=280, blank=True)
    category = models.CharField(max_length=24, choices=[
        ("circular", "School circular"), ("report", "School report"),
        ("letter", "Letter"), ("other", "Other"),
    ], default="circular")
    document = models.FileField(
        upload_to="parent_documents/%Y/%m/",
        validators=[FileExtensionValidator(allowed_extensions=["pdf", "png", "jpg", "jpeg"])],
    )
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, null=True, blank=True)
    class_level = models.ForeignKey("academics.ClassLevel", on_delete=models.PROTECT, null=True, blank=True)
    is_published = models.BooleanField(default=False)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def clean(self):
        if self.student_id and self.class_level_id:
            raise ValidationError("Choose a student or class, not both.")

    def __str__(self):
        return self.title


class ParentConversation(SchoolScopedModel):
    """A private school/guardian thread, optionally associated with a child."""

    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT, related_name="conversations")
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, null=True, blank=True)
    subject = models.CharField(max_length=160)
    is_closed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def clean(self):
        if self.parent_id and self.school_id and self.parent.school_id != self.school_id:
            raise ValidationError("Parent must belong to the same school.")
        if self.student_id and (
            self.student.school_id != self.school_id or self.student.parent_guardian_id != self.parent_id
        ):
            raise ValidationError("Child must belong to this parent and school.")

    def __str__(self):
        return self.subject


class ParentMessage(SchoolScopedModel):
    conversation = models.ForeignKey(ParentConversation, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    sender_role = models.CharField(max_length=10, choices=[("parent", "Parent"), ("staff", "School staff")])
    body = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def clean(self):
        if self.conversation_id and self.school_id != self.conversation.school_id:
            raise ValidationError("Message and thread must belong to the same school.")
        if self.sender_role == "parent" and self.conversation_id and self.conversation.parent.user_id != self.sender_id:
            raise ValidationError("Only the linked parent can send a parent message.")


class ParentProfileChangeRequest(SchoolScopedModel):
    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT, related_name="profile_requests")
    phone = models.CharField(max_length=30)
    alternative_phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=[
        ("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected"),
    ], default="pending")
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at", "-pk"]

    def clean(self):
        if self.parent_id and self.school_id and self.parent.school_id != self.school_id:
            raise ValidationError("Parent and request must belong to the same school.")


class ParentLeaveRequest(SchoolScopedModel):
    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.PROTECT, related_name="leave_requests")
    student = models.ForeignKey("students.Student", on_delete=models.PROTECT, related_name="parent_leave_requests")
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.TextField(max_length=800)
    status = models.CharField(max_length=12, choices=[
        ("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected"),
    ], default="pending")
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at", "-pk"]

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError("End date cannot be before start date.")
        if self.parent_id and self.school_id and self.parent.school_id != self.school_id:
            raise ValidationError("Parent and request must belong to the same school.")
        if self.student_id and (
            self.student.school_id != self.school_id or self.student.parent_guardian_id != self.parent_id
        ):
            raise ValidationError("Leave request must be for your own child in this school.")


class SchoolCalendarEvent(SchoolScopedModel):
    title = models.CharField(max_length=160)
    description = models.TextField(max_length=1000, blank=True)
    start_date = models.DateField()
    end_date = models.DateField()
    class_level = models.ForeignKey("academics.ClassLevel", on_delete=models.PROTECT, null=True, blank=True)
    is_published = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start_date", "pk"]

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError("End date cannot be before start date.")
        if self.class_level_id and self.school_id and self.class_level.school_id != self.school_id:
            raise ValidationError("Class must belong to the same school.")


class ParentNotificationRead(SchoolScopedModel):
    parent = models.ForeignKey("students.ParentGuardian", on_delete=models.CASCADE)
    notification_key = models.CharField(max_length=180)
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["school", "parent", "notification_key"], name="sl_unique_parent_notification_read"
        )]
