from django.http import JsonResponse
from django.urls import include, path
from rest_framework.authtoken.views import obtain_auth_token


def health(_request):
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("api/health/", health),
    path("api/auth/token/", obtain_auth_token),
    path("api/auth/", include("apps.accounts.urls")),
    path("api/wallet/", include("apps.wallets.urls")),
    path("api/sessions/", include("apps.consultations.urls")),
]
