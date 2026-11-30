from django.urls import path

from .views import LoginView, LogoutView, PasswordChangeView, ProfileView

app_name = "accounts"

urlpatterns = [
    path("acceso/", LoginView.as_view(), name="login"),
    path("salir/", LogoutView.as_view(), name="logout"),
    path("contrasena/", PasswordChangeView.as_view(), name="password_change"),
    path("perfil/", ProfileView.as_view(), name="profile"),
]
