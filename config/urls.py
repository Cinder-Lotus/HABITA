"""Root URL configuration. Routes are added by each app as it is built."""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("", include("core.urls")),
    path("inspecciones/", include("inspections.urls")),
]
