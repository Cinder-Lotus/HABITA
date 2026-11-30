from django.urls import path

from inspections import consultation_views, evidence_delivery, views

app_name = "inspections"

urlpatterns = [
    path("", views.drafts, name="drafts"),
    path("nueva/", views.create, name="create"),
    path("tablero/", consultation_views.dashboard, name="dashboard"),
    path("reportes/", consultation_views.reports, name="reports"),
    path("consulta/", consultation_views.admin_reports, name="admin_reports"),
    path("consulta/panel/", consultation_views.admin_dashboard, name="admin_dashboard"),
    path("consulta/funcionarios/", consultation_views.admin_officials, name="admin_officials"),
    path(
        "consulta/funcionarios/<int:user_id>/",
        consultation_views.admin_official_reports,
        name="admin_official_reports",
    ),
    path("consulta/<int:inspection_id>/", consultation_views.admin_detail, name="admin_detail"),
    path("<int:inspection_id>/", views.detail, name="detail"),
    path("<int:inspection_id>/continuar/", views.resume, name="resume"),
    path("<int:inspection_id>/vivienda/", views.housing, name="housing"),
    path("<int:inspection_id>/elementos/", views.elements, name="elements"),
    path("<int:inspection_id>/elementos/nuevo/", views.element_add, name="element_add"),
    path("<int:inspection_id>/elementos/<int:element_id>/", views.element_edit, name="element_edit"),
    path("<int:inspection_id>/elementos/<int:element_id>/quitar/", views.element_remove, name="element_remove"),
    path("<int:inspection_id>/evidencias/", views.evidence, name="evidence"),
    path(
        "<int:inspection_id>/evidencias/elementos/<int:element_id>/subir/", views.evidence_add, name="evidence_add"
    ),
    path(
        "<int:inspection_id>/evidencias/<int:evidence_id>/descripcion/",
        views.evidence_describe,
        name="evidence_describe",
    ),
    path("<int:inspection_id>/evidencias/<int:evidence_id>/quitar/", views.evidence_remove, name="evidence_remove"),
    path("<int:inspection_id>/seguro/", views.insurance, name="insurance"),
    path("<int:inspection_id>/dictamen/", views.verdict, name="verdict"),
    path("<int:inspection_id>/revision/", views.review, name="review"),
    path(
        "<int:inspection_id>/evidencias/<int:evidence_id>/ver/",
        evidence_delivery.preview,
        name="evidence_preview",
    ),
    path(
        "<int:inspection_id>/evidencias/<int:evidence_id>/descargar/",
        evidence_delivery.download,
        name="evidence_download",
    ),
]
