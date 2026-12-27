from django.conf import settings
from django.db import models

from homepage.models import Payment


class FinanceReceipt(models.Model):
    """Money that finance saw arrive on the company's own MTN, Airtel or bank account."""

    METHOD_CHOICES = [m for m in Payment.PAYMENT_METHOD if m[0] != "cash"]

    method = models.CharField(max_length=20, choices=METHOD_CHOICES)
    transaction_id = models.CharField(max_length=40)
    amount = models.DecimalField(max_digits=15, decimal_places=2, help_text="Amount received in RWF")
    note = models.CharField(max_length=160, blank=True)
    entered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    payment = models.OneToOneField(Payment, null=True, blank=True, on_delete=models.PROTECT, related_name="receipt")
    matched_at = models.DateTimeField(null=True, blank=True)  # once set, the ID is spent
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(fields=["method", "transaction_id"], name="receipt_id_unique"),
        ]

    def __str__(self):
        return f"{self.get_method_display()} {self.transaction_id}"


class PaymentEvent(models.Model):
    """Payment history. Rows are only ever added; a database trigger refuses changes (SQLite)."""

    payment = models.ForeignKey(Payment, on_delete=models.PROTECT, related_name="events")
    action = models.CharField(max_length=40)
    transaction_id = models.CharField(max_length=40, blank=True)
    note = models.CharField(max_length=255, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_name = models.CharField(max_length=150, default="System")  # survives a deleted account
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.action} ({self.actor_name})"

    @property
    def action_label(self):
        if self.action == "id_submitted":
            return "Transaction ID submitted"
        return self.action.replace("_", " ").capitalize()
