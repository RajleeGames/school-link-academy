from django.contrib import admin
from django.urls import include, path
from schools.media_views import serve_school_media
from schools.views import public_school_apply
from schools.website_intake import website_school_application
from schools.invitations import SchoolAdminInviteView


urlpatterns = [
    path("integrations/website/applications/", website_school_application, name="website_school_application"),
    path("school-invite/<uidb64>/<token>/", SchoolAdminInviteView.as_view(), name="school_admin_invite"),
    path("apply/", public_school_apply, name="public_school_apply"),
    path("media/<path:asset_path>", serve_school_media, name="school_media"),
    path("platform/", include("schools.platform_urls")),
    
    path("i18n/", include("django.conf.urls.i18n")),
    path("admin/", admin.site.urls),

   path("", include("accounts.urls")),

    path("", include("dashboard.urls")),

    path("school/", include("schools.urls")),
    path("academics/", include("academics.urls")),
    path("students/", include("students.urls")),
    path("staff/", include("staff.urls")),
    path("attendance/", include("attendance.urls")),
    path("fees/", include("fees.urls")),
    path("expenses/", include("expenses.urls")),
    path("reports/", include("reports.urls")),
    path("exams/", include("exams.urls")),
    path("audit/", include("audit.urls")),
    path("timetable/", include("timetable.urls")),
    path("homework/", include("homework.urls")),
    path("discipline/", include("discipline.urls")),
    path("library/", include("library.urls")),
    path("hostel/", include("hostel.urls")),
    path("transport/", include("transport.urls")),
    path("inventory/", include("inventory.urls")),
    path("payroll/", include("payroll.urls")),
    path("communications/", include("communications.urls")),
]
