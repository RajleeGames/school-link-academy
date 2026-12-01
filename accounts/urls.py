from django.urls import path

from . import views, phase9_views


urlpatterns = [
    path("login/", views.SchoolLoginView.as_view(), name="login"),
    path("account/security/", views.account_security, name="account_security"),
    path("parent-activate/", views.parent_phone_activation, name="parent_phone_activation"),
    path("logout/", views.SchoolLogoutView.as_view(), name="logout"),
    path("password/change/", views.password_change, name="password_change"),
    path("redirect/", views.account_redirect, name="account_redirect"),

    path("roles/", views.user_role_list, name="user_role_list"),
    path("roles/<int:pk>/edit/", views.user_role_update, name="user_role_update"),
    path("roles/<int:pk>/reset-password/", views.user_reset_password, name="user_reset_password"),

    path("parent-portal/", views.parent_portal_home, name="parent_portal_home"),
    path("parent-portal/student/<int:student_id>/invoices/", views.parent_student_invoices, name="parent_student_invoices"),
    path("parent-portal/student/<int:student_id>/payments/", views.parent_student_payments, name="parent_student_payments"),
    path("parent-portal/student/<int:student_id>/results/", views.parent_student_results, name="parent_student_results"),
    path("parent-portal/student/<int:student_id>/attendance/", views.parent_student_attendance, name="parent_student_attendance"),
    path("parent-portal/notifications/", views.parent_notifications, name="parent_notifications"),
    path("parent-portal/documents/", views.parent_documents, name="parent_documents"),
    path("parent-portal/documents/<int:pk>/download/", views.parent_document_download, name="parent_document_download"),
    path("parent-portal/messages/", phase9_views.parent_conversations, name="parent_conversations"),
    path("parent-portal/messages/new/", phase9_views.parent_conversation_create, name="parent_conversation_create"),
    path("parent-portal/messages/<int:pk>/", phase9_views.parent_conversation_detail, name="parent_conversation_detail"),
    path("parent-portal/profile/", phase9_views.parent_profile_requests, name="parent_profile_requests"),
    path("parent-portal/leave/", phase9_views.parent_leave_requests, name="parent_leave_requests"),
    path("parent-portal/homework/", phase9_views.parent_homework, name="parent_homework"),
    path("parent-portal/homework/<int:pk>/download/", phase9_views.parent_homework_download, name="parent_homework_download"),
    path("parent-portal/calendar/", phase9_views.parent_calendar, name="parent_calendar"),
    path("parent-portal/notifications/mark-read/", phase9_views.parent_notifications_mark_read, name="parent_notifications_mark_read"),
    path("parent-portal/student/<int:student_id>/results/<int:exam_id>/pdf/", phase9_views.parent_report_card_pdf, name="parent_report_card_pdf"),
    path("parents/portal-materials/", views.parent_materials_manage, name="parent_materials_manage"),
    path("parents/portal-materials/notices/add/", views.parent_notice_create, name="parent_notice_create"),
    path("parents/portal-materials/notices/<int:pk>/edit/", views.parent_notice_edit, name="parent_notice_edit"),
    path("parents/portal-materials/documents/add/", views.parent_document_create, name="parent_document_create"),
    path("parents/portal-materials/documents/<int:pk>/edit/", views.parent_document_edit, name="parent_document_edit"),
    path("parents/inbox/", phase9_views.staff_parent_inbox, name="staff_parent_inbox"),
    path("parents/inbox/<int:pk>/", phase9_views.staff_parent_thread, name="staff_parent_thread"),
    path("parents/requests/", phase9_views.staff_parent_requests, name="staff_parent_requests"),
    path("parents/requests/profile/<int:pk>/review/", phase9_views.staff_review_profile_request, name="staff_review_profile_request"),
    path("parents/requests/leave/<int:pk>/review/", phase9_views.staff_review_leave_request, name="staff_review_leave_request"),
    path("parents/calendar/", phase9_views.staff_calendar, name="staff_calendar"),
    path("parents/calendar/add/", phase9_views.staff_calendar_edit, name="staff_calendar_create"),
    path("parents/calendar/<int:pk>/edit/", phase9_views.staff_calendar_edit, name="staff_calendar_edit"),

    path("parents/<int:pk>/create-login/", views.create_parent_login, name="create_parent_login"),
]
