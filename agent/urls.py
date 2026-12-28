from django.urls import path

from . import views as v

urlpatterns = [
    # Handled by DashboardPassword when a password is set.
    path("sign-in/", v.no_password, name="sign_in"),
    path("sign-out/", v.no_password, name="sign_out"),
    path("", v.applied, name="applied"),
    path("queue/", v.queue, name="queue"),
    path("needs-you/", v.needs, name="needs"),
    path("log/", v.log, name="log"),
    path("log/live/", v.log_live, name="log_live"),
    path("log/chat/", v.log_chat, name="log_chat"),
    path("log/<int:pk>/", v.log, name="log_line"),
    path("costs/", v.costs, name="costs"),
    path("funnel/", v.funnel, name="funnel"),
    path("settings/", v.settings_page, name="settings"),
    path("settings/<slug:part>/", v.save_settings, name="save"),
    path("control/<slug:action>/", v.control, name="control"),
    path("app/<int:pk>/", v.detail, name="detail"),
    path("app/<int:pk>/<slug:action>/", v.act, name="act"),
    path("file/<int:pk>/<slug:kind>/", v.app_file, name="file"),
    path("shot/<int:pk>/", v.step_shot, name="shot"),
]
