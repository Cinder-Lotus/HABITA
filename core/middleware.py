"""Coherent answers to HTMX requests (SPEC-E2, section 8; E2-TA8).

An HTMX request expects a fragment. If the answer is a redirect (expired
session, temporary password, an inspection that is already submitted) the
browser would follow it silently and HTMX would swap the whole target page
into the fragment; if it is a 403 or 404, HTMX would show nothing. This
middleware turns a redirect into an HX-Redirect for the browser to follow
and asks HTMX to reload the page on a 403 or 404, so the full error page is
shown. Requests without HTMX are untouched. It is domain-free.
"""

from django.http import HttpResponse

RELOADED_STATUS_CODES = frozenset({403, 404})
# Cache rules set by inner middleware (no-store for signed-in users) still apply.
PRESERVED_HEADERS = ("Cache-Control", "Expires", "Vary")


class HtmxNavigationMiddleware:
    """Place before the middleware whose redirects it must translate (session, login, password)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.headers.get("HX-Request") != "true":
            return response
        if response.status_code in (301, 302, 303, 307, 308):
            redirect = HttpResponse(status=200)
            redirect["HX-Redirect"] = response["Location"]
            for header in PRESERVED_HEADERS:
                if header in response:
                    redirect[header] = response[header]
            redirect.cookies = response.cookies
            return redirect
        if response.status_code in RELOADED_STATUS_CODES:
            response["HX-Refresh"] = "true"
        return response
