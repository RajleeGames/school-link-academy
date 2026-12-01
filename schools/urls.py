from django.urls import path

from . import views
from . import help_views
from . import import_views

urlpatterns = [
    path("data-import/", import_views.home, name="school_import_home"),
    path("data-import/template/<str:kind>/", import_views.download, name="school_import_template"),
    path("data-import/process/", import_views.process, name="school_import_process"),
    path("select/", views.select_school, name="school_select"),
    path("getting-started/", views.school_getting_started, name="school_getting_started"),
    path("profile/", views.school_profile, name="school_profile"),
    path("subscription/", views.school_subscription_status, name="school_subscription_status"),
    path("help/", help_views.school_help_center, name="school_help_center"),
    path("help/new/", help_views.school_help_new, name="school_help_new"),
    path("help/<int:pk>/", help_views.school_help_detail, name="school_help_detail"),

    path("branches/", views.school_branch_list, name="school_branch_list"),
    path("branches/add/", views.school_branch_create, name="school_branch_create"),
    path("branches/<int:pk>/edit/", views.school_branch_update, name="school_branch_update"),

    path("settings/", views.system_settings, name="system_settings"),

    path("permissions/", views.user_permissions, name="user_permissions"),
    path("permissions/<int:pk>/edit/", views.user_permission_update, name="user_permission_update"),
]
