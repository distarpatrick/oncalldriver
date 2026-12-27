from django.contrib import admin

from . import models
from .whatsapp_admin import WhatsAppMessageAdmin  # noqa: F401  registers WhatsApp messages


class ReadOnlyAdmin(admin.ModelAdmin):
    """Money and history are changed only through the site, where the payment rules apply."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(models.Car)
class CarAdmin(admin.ModelAdmin):
    list_display = ("title", "brand", "year", "price", "status")
    list_filter = ("status", "brand")
    search_fields = ("title", "registration_plate", "model")


@admin.register(models.SupportTicket)
class TicketAdmin(admin.ModelAdmin):
    list_display = ("ticket_number", "subject", "submitted_by", "priority", "status")
    list_filter = ("status", "priority")


@admin.register(models.CustomUser)
class UserAdmin(ReadOnlyAdmin):
    list_display = ("full_name", "email", "role", "is_active")
    list_filter = ("role", "is_active")
    search_fields = ("full_name", "email", "phone")
    exclude = ("password",)


@admin.register(models.Booking)
class BookingAdmin(ReadOnlyAdmin):
    list_display = ("booking_number", "customer", "car", "status", "amount_paid", "remaining_balance")
    list_filter = ("status",)


@admin.register(models.VisitSchedule)
class VisitAdmin(ReadOnlyAdmin):
    list_display = ("schedule_number", "customer", "car", "visit_date", "status", "fee_paid")
    list_filter = ("status",)


@admin.register(models.Payment)
class PaymentAdmin(ReadOnlyAdmin):
    list_display = ("payment_number", "customer", "amount", "payment_method", "transaction_id", "status")
    list_filter = ("status", "payment_method")
    search_fields = ("payment_number", "transaction_id", "customer__full_name")


@admin.register(models.AuditLog)
class AuditAdmin(ReadOnlyAdmin):
    list_display = ("timestamp", "user", "action", "model_affected", "description")


admin.site.register([models.CarBrand, models.CompanyCarOwner, models.CarReview, models.CarComment, models.Promotion,
                     models.SiteMessage])
