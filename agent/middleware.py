import time

from django.conf import settings
from django.db import connection
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme


class Health:
    """/healthz for the hosting service. Runs before the host check and shows nothing private."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path != "/healthz":
            return self.get_response(request)
        connection.ensure_connection()
        return HttpResponse("ok", content_type="text/plain")


class DashboardPassword:
    """One password for the whole dashboard, which holds personal data. Changing it signs everyone out."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):  # after the CSRF check
        if not settings.DASHBOARD_PASSWORD:
            return None
        mark = salted_hmac("dashboard", settings.DASHBOARD_PASSWORD).hexdigest()
        if request.path == "/sign-out/" and request.method == "POST":
            request.session.flush()
            return HttpResponseRedirect("/sign-in/")
        signed_in = constant_time_compare(request.session.get("in", ""), mark)
        if request.path != "/sign-in/":
            if signed_in:
                return None
            if request.headers.get("HX-Request"):  # a list click after the session ended
                r = HttpResponse(status=401)
                r["HX-Redirect"] = "/sign-in/"
                return r
            return HttpResponseRedirect("/sign-in/" + (f"?next={request.path}" if request.method == "GET" and request.path != "/" else ""))
        go = request.POST.get("next") or request.GET.get("next") or "/"
        if not go.startswith("/") or not url_has_allowed_host_and_scheme(go, allowed_hosts=None):
            go = "/"
        if request.method == "POST":
            if constant_time_compare(request.POST.get("password", ""), settings.DASHBOARD_PASSWORD):
                request.session["in"] = mark
                return HttpResponseRedirect(go)
            time.sleep(1)  # slows guessing
        return render(request, "agent/sign_in.html", {"next": go, "wrong": request.method == "POST"}, status=401 if request.method == "POST" else 200)
