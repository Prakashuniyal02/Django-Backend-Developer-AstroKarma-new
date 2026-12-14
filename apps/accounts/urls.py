from django.urls import path

from .views import ProviderListView, RegisterView

urlpatterns = [
    path("register/", RegisterView.as_view()),
    path("providers/", ProviderListView.as_view()),
]
