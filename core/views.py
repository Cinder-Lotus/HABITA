from django.contrib import admin
from django.views.generic import TemplateView


class HomeView(TemplateView):
    """Home page by profile (SPEC-E1, TA11; SPEC-E4, RE4-01).

    The entries come from the apps' context processors (app_navigation,
    app_actions); the administration is offered only to whom the admin site admits.
    """

    template_name = "core/home.html"

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "admin_available": admin.site.has_permission(self.request)}
