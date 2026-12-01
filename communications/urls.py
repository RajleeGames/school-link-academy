from django.urls import path
from . import views


urlpatterns = [
    path("", views.sms_home, name="sms_home"),
    path("new/", views.sms_compose, name="sms_compose"),
    path("campaign/<int:pk>/", views.sms_campaign_detail, name="sms_campaign_detail"),
    path("campaign/<int:pk>/send-now/", views.sms_campaign_send_now, name="sms_campaign_send_now"),
    path("campaign/<int:pk>/state/", views.sms_campaign_state, name="sms_campaign_state"),
    path("templates/", views.sms_templates, name="sms_templates"),
    path("contacts/", views.sms_contacts, name="sms_contacts"),
    path("contacts/<int:pk>/consent/", views.sms_update_consent, name="sms_update_consent"),
    path("settings/", views.sms_settings, name="sms_settings"),
    path("automations/", views.sms_automations, name="sms_automations"),
]
