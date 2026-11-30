"""Keep signed-in pages out of shared and browser caches (SPEC-E1, CA-E1-04).

Every response to a signed-in user is marked no-store and private, so a
browser should not show it from its cache after logout. These headers are a
request to the browser, not a guarantee: back-forward behaviour still varies
between browsers.
"""

from django.utils.cache import add_never_cache_headers


class NoStoreForAuthenticatedMiddleware:
    """Mark responses for signed-in users as not cacheable. Place after AuthenticationMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.user.is_authenticated:
            add_never_cache_headers(response)
        return response
