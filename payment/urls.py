from django.urls import path

from . import views

app_name = "payment"

urlpatterns = [
    # Customer
    path("<uuid:pk>/", views.pay, name="pay"),
    path("<uuid:pk>/method/", views.change_method, name="method"),
    path("<uuid:pk>/sent/", views.sent, name="sent"),
    path("<uuid:pk>/submit/", views.submit, name="submit"),
    path("<uuid:pk>/status/", views.status, name="status"),
    path("<uuid:pk>/retry/", views.retry, name="retry"),
    path("booking/<uuid:pk>/balance/", views.balance, name="balance"),
    path("booking/<uuid:pk>/cancel/", views.cancel_booking, name="cancel_booking"),
    # Finance
    path("desk/", views.desk, name="desk"),
    path("desk/export.csv", views.export_csv, name="export"),
    path("desk/<uuid:pk>/", views.desk_detail, name="desk_detail"),
    path("desk/<uuid:pk>/reject/", views.reject, name="reject"),
]
