from django.urls import path

from . import views
from . import help_views
from . import phase19_views


urlpatterns = [
    path("notifications/", phase19_views.platform_notifications, name="platform_notifications"),
    path("sms-balances/", phase19_views.platform_sms_balances, name="platform_sms_balances"),
    path("sms-balances/<int:school_id>/", phase19_views.platform_sms_school_detail, name="platform_sms_school_detail"),
    path("sms-balances/<int:school_id>/update/", phase19_views.platform_sms_update, name="platform_sms_update"),
    path("", views.platform_dashboard, name="platform_dashboard"),
    path("schools/new/", views.platform_create_school, name="platform_create_school"),
    path("schools/<int:pk>/", views.platform_school_detail, name="platform_school_detail"),
    path("schools/<int:pk>/status/", views.platform_school_status, name="platform_school_status"),
    path("schools/<int:pk>/subscription/new/", views.platform_subscription_create, name="platform_subscription_create"),
    path("schools/<int:pk>/subscription/enforcement/", views.platform_subscription_enforcement, name="platform_subscription_enforcement"),
    path("schools/<int:pk>/payment/new/", views.platform_payment_create, name="platform_payment_create"),
    path("plans/", views.platform_plans, name="platform_plans"),
    path("plans/new/", views.platform_plan_edit, name="platform_plan_create"),
    path("plans/<int:pk>/edit/", views.platform_plan_edit, name="platform_plan_edit"),
    path("applications/", views.platform_applications, name="platform_applications"),
    path("applications/<int:pk>/", views.platform_application_review, name="platform_application_review"),
    path("support/", help_views.platform_support_inbox, name="platform_support_inbox"),
    path("support/settings/", help_views.platform_support_settings, name="platform_support_settings"),
    path("support/<int:pk>/", help_views.platform_support_detail, name="platform_support_detail"),
]
