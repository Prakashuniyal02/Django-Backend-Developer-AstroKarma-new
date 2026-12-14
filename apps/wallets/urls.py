from django.urls import path

from .views import (
    RechargeView,
    RechargeWebhookView,
    WalletTransactionListView,
    WalletView,
)

urlpatterns = [
    path("", WalletView.as_view()),
    path("transactions/", WalletTransactionListView.as_view()),
    path("recharge/", RechargeView.as_view()),
    path("recharge/webhook/", RechargeWebhookView.as_view()),
]
