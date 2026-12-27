"""Payment verification by matching transaction IDs, the same method DistarMotel uses.

There is NO connection to MTN, Airtel or a bank. A payment succeeds only when the transaction ID
typed by the customer equals one that finance typed from the company's own account, for the same
method, and the amount received covers the amount due. Either side may type first.
Cash is confirmed by finance when it is handed over.
"""
import uuid
import re
from datetime import timedelta
from decimal import ROUND_UP, Decimal

from django.db import IntegrityError, connection, transaction
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils import timezone

from homepage.models import AuditLog, Booking, Car, CustomUser, Notification, Payment, Refund, SiteSettings, VisitSchedule

from .models import FinanceReceipt, PaymentEvent

MATCHED_METHODS = ("mtn_momo", "airtel_money", "bank_transfer")
FINANCE_ROLES = ("super_admin", "admin", "accountant", "manager")
BOOKABLE = ("available", "scheduled")
MAX_ATTEMPTS = 5

# MTN SMS: TxId: 12345678901 (the SMS may show *161* before it)
MTN_ID = re.compile(r"(?:\*161\*\s*)?TXID\s*:\s*(\d{8,20})(?![A-Z0-9])")
# Airtel SMS: *165* TID MP261226.1331.Q05033*S*
AIRTEL_ID = re.compile(r"\*165\*\s*TID[\s:]*(MP\d{6})\s*\.\s*(\d{4})\s*\.\s*([A-Z]\d{5})(?![A-Z0-9])")
BANK_ID = re.compile(r"[A-Z0-9][A-Z0-9./-]{5,39}")

LOOK = {
    "mtn_momo": {"name": "MTN MoMo", "icon": "fa-mobile-screen", "code_label": "MoMo Pay code", "hint": "Copy it from the MoMo SMS, starting with TxId:",
                 "example": "TxId: 12345678901"},
    "airtel_money": {"name": "Airtel Money", "icon": "fa-mobile-screen", "code_label": "Airtel Money code", "hint": "Copy it from the Airtel SMS, starting with *165* TID MP",
                     "example": "*165* TID MP261226.1331.Q05033*S*"},
    "bank_transfer": {"name": "Bank Transfer", "icon": "fa-building-columns", "code_label": "Account number", "hint": "Copy the reference number from your bank slip or app",
                      "example": "FT26361ABC123"},
    "cash": {"name": "Cash (In Person)", "icon": "fa-money-bill", "code_label": "", "hint": "", "example": ""},
}


class PaymentError(Exception):
    """A rule was not met. The message is safe to show to the user."""


def whole_rwf(amount):
    """Nobody can send a fraction of a franc."""
    return Decimal(amount).quantize(Decimal("1"), rounding=ROUND_UP)


def normalize_txid(method, raw):
    text = str(raw or "").strip().upper()
    if method == "mtn_momo":
        found = MTN_ID.match(text)
        if not found:
            raise PaymentError("Copy the MTN transaction ID from the SMS, starting with TxId: like TxId: 12345678901")
        return found.group(1)
    if method == "airtel_money":
        found = AIRTEL_ID.match(text)
        if not found:
            raise PaymentError("Copy the Airtel transaction ID from the start of the SMS, "
                               "like *165* TID MP261226.1331.Q05033*S*")
        return ".".join(found.groups())
    if method == "bank_transfer":
        text = re.sub(r"\s+", "", text)
        if not BANK_ID.fullmatch(text):
            raise PaymentError("Enter the bank reference: 6 to 40 letters and numbers, like FT26361ABC123")
        return text
    raise PaymentError("Cash payments have no transaction ID.")


def pay_details(method, amount):
    """Where to send the money. An empty code means the method is not set up."""
    site = SiteSettings.objects.first() or SiteSettings()
    code = {"mtn_momo": site.payment_mtn_code, "airtel_money": site.payment_airtel_code,
            "bank_transfer": site.payment_account}.get(method, "").strip()
    ussd = f"*182*8*1*{code}*{whole_rwf(amount)}#" if method == "mtn_momo" and code else ""
    look = dict(LOOK[method])
    if method == "bank_transfer" and site.payment_bank_name:
        look["name"] = site.payment_bank_name
    return {**look, "key": method, "code": code, "account_name": site.payment_account_name,
            "ussd": ussd, "ussd_link": ussd.replace("#", "%23"),
            "available": method == "cash" or bool(code)}


def guest_customer(session, full_name, phone):
    """The customer record behind a booking made without signing in.

    It never joins an existing account, even with the same phone or email. The same browser keeps the same guest."""
    guest = CustomUser.objects.filter(pk=session.get("guest_id"), email__endswith="@guest.invalid").first()
    if guest is None or guest.phone != phone:
        waiting = Payment.objects.filter(
            customer__phone=phone, customer__email__endswith="@guest.invalid", status="pending").count()
        if waiting >= 5:
            raise PaymentError("This phone number already has 5 unpaid requests. Pay for one of them or contact us.")
        guest = CustomUser.objects.create_user(
            f"{uuid.uuid4().hex}@guest.invalid", None, full_name=full_name, phone=phone, role="customer")
        session["guest_id"] = str(guest.pk)
    return guest


def default_method():
    """Preselected on the payment page, where the customer can choose another one."""
    return next(m for m in LOOK if pay_details(m, 0)["available"])


def wait_minutes():
    site = SiteSettings.objects.first()
    return site.payment_wait_minutes if site else 3


# --- Small helpers -----------------------------------------------------------------------------

def _log(payment, action, actor=None, note=""):
    PaymentEvent.objects.create(payment=payment, action=action, transaction_id=payment.transaction_id[:40],
                                note=note[:255], actor=actor, actor_name=actor.full_name if actor else "System")


def _audit(actor, action, payment, description, ip=None):
    AuditLog.objects.create(user=actor, action=action, model_affected="Payment", object_id=str(payment.pk),
                            description=description, ip_address=ip)


def _link(name, payment, base_url):
    return f"{base_url}{reverse(name, args=[payment.pk])}" if base_url else ""


def _tell(payment, title, message, base_url=""):
    Notification.objects.create(user=payment.customer, title=title, message=message, notif_type="payment",
                                link=_link("payment:pay", payment, base_url))


def _tell_finance(payment, title, message, base_url=""):
    link = _link("payment:desk_detail", payment, base_url)
    Notification.objects.bulk_create([
        Notification(user=u, title=title, message=message, notif_type="payment", link=link)
        for u in CustomUser.objects.filter(role__in=FINANCE_ROLES, is_active=True)])


def _one_at_a_time():
    """Customer and finance may type the same ID at the same moment; one must see the other's entry.

    SQLite already does this (transaction_mode in settings)."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(7270001)")


def _lock(payment):
    return Payment.objects.select_for_update().get(pk=payment.pk)


def closed_reason(payment):
    """Why this payment no longer has something to pay for, or an empty string."""
    if payment.booking_id:
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id) \
            if transaction.get_connection().in_atomic_block else payment.booking
        if booking.status == "cancelled":
            return "This booking was cancelled."
        if booking.status == "pending":
            car = Car.objects.get(pk=booking.car_id)
            if car.status not in BOOKABLE:
                return "This car is no longer available."
        return ""
    if payment.schedule_id:
        return "This visit was cancelled." if payment.schedule.status == "cancelled" else ""
    return "This payment is no longer linked to a booking or visit."


def refresh_booking_totals(booking):
    """Amount paid is what finance verified, never what the customer promised."""
    paid = booking.payments.filter(status="success").aggregate(t=Sum("amount"))["t"] or Decimal(0)
    booking.amount_paid, booking.remaining_balance = paid, booking.total_price - paid
    Booking.objects.filter(pk=booking.pk).update(
        amount_paid=paid, remaining_balance=booking.remaining_balance, updated_at=timezone.now())


# --- Customer side -----------------------------------------------------------------------------

@transaction.atomic
def change_method(payment, method):
    payment = _lock(payment)
    if method not in LOOK:
        raise PaymentError("Choose a payment method from the list.")
    if payment.status != "pending" or payment.sent_at:
        raise PaymentError("The method cannot be changed after the money is sent.")
    if not pay_details(method, payment.amount)["available"]:
        raise PaymentError("This payment method is not set up yet. Please use another one.")
    if payment.payment_method != method:
        payment.payment_method = method
        payment.save(update_fields=["payment_method"])
        _log(payment, "method_changed", payment.customer, payment.get_payment_method_display())
    return payment


@transaction.atomic
def mark_sent(payment, base_url=""):
    """The customer says the money is sent: alert finance and start the waiting period."""
    payment = _lock(payment)
    if payment.status != "pending":
        raise PaymentError("This payment is no longer open.")
    if payment.payment_method not in MATCHED_METHODS:
        raise PaymentError("Cash is paid at our office. Our staff confirm it there.")
    if payment.sent_at:
        return payment
    reason = closed_reason(payment)
    if reason:
        raise PaymentError(f"{reason} Please do not send money.")
    if not pay_details(payment.payment_method, payment.amount)["available"]:
        raise PaymentError("This payment method is not set up yet. Please use another one.")
    payment.sent_at = timezone.now()
    payment.submit_allowed_at = payment.sent_at + timedelta(minutes=wait_minutes())
    payment.save(update_fields=["sent_at", "submit_allowed_at"])
    _log(payment, "money_sent", payment.customer)
    _tell_finance(payment, f"Check {LOOK[payment.payment_method]['name']}: {payment.amount:,.0f} RWF",
                  f"{payment.customer.full_name} says the money is sent ({payment.payment_number}).", base_url)
    return payment


@transaction.atomic
def submit_transaction_id(payment, raw, base_url=""):
    _one_at_a_time()
    payment = _lock(payment)
    if payment.status != "pending":
        raise PaymentError("This payment is no longer open.")
    if payment.sent_at is None:
        raise PaymentError("Send the money first, then press “I have sent the money”.")
    if timezone.now() < payment.submit_allowed_at:
        raise PaymentError("Please wait until the timer ends before entering your transaction ID.")
    txid = normalize_txid(payment.payment_method, raw)
    if payment.submit_attempts >= MAX_ATTEMPTS:
        raise PaymentError("Too many changes. Please contact us so we can help.")
    receipt = FinanceReceipt.objects.select_for_update().filter(
        method=payment.payment_method, transaction_id=txid).first()
    payment.transaction_id = txid
    payment.submit_attempts += 1
    try:
        if receipt and receipt.payment_id:
            raise IntegrityError
        with transaction.atomic():
            payment.save(update_fields=["transaction_id", "submit_attempts"])
    except IntegrityError as exc:  # does not say whose payment it belongs to
        raise PaymentError("This transaction ID cannot be used. Check it and try again.") from exc
    _log(payment, "id_submitted", payment.customer)
    if not _match(payment, receipt, base_url=base_url):
        _tell_finance(payment, f"Payment {payment.payment_number} is waiting for verification",
                      f"{payment.get_payment_method_display()} · {payment.amount:,.0f} RWF", base_url)
    return payment


@transaction.atomic
def retry_payment(payment):
    """A new attempt after finance rejected the last one."""
    payment = _lock(payment)
    if payment.status != "failed":
        raise PaymentError("Only a rejected payment can be tried again.")
    same = Payment.objects.filter(booking=payment.booking, schedule=payment.schedule, purpose=payment.purpose)
    current = same.filter(status__in=("pending", "success")).first()
    if current and (payment.booking_id or payment.schedule_id):
        return current
    reason = closed_reason(payment)
    if reason:
        raise PaymentError(reason)
    new = Payment.objects.create(
        booking=payment.booking, schedule=payment.schedule, customer=payment.customer, amount=payment.amount,
        payment_method=payment.payment_method, purpose=payment.purpose, phone_number=payment.phone_number)
    _log(new, "started", payment.customer, f"Try again after {payment.payment_number}")
    return new


@transaction.atomic
def start_balance_payment(booking):
    """The second payment of a customer who paid half."""
    booking = Booking.objects.select_for_update().get(pk=booking.pk)
    if booking.status != "confirmed" or booking.remaining_balance <= 0:
        raise PaymentError("There is no remaining balance to pay on this booking.")
    current = booking.payments.filter(status="pending").first()
    if current:
        return current
    last = booking.payments.first()
    new = Payment.objects.create(
        booking=booking, customer=booking.customer, amount=whole_rwf(booking.remaining_balance),
        payment_method=last.payment_method if last else "mtn_momo", purpose="remaining_balance",
        phone_number=booking.customer.phone or "")
    _log(new, "started", booking.customer, "Remaining balance")
    return new


@transaction.atomic
def cancel_booking(booking):
    booking = Booking.objects.select_for_update().get(pk=booking.pk)
    if booking.status != "pending":
        raise PaymentError("Only a booking that is waiting for payment can be cancelled here.")
    for payment in booking.payments.filter(status="pending"):
        if payment.sent_at:
            raise PaymentError("Your payment is being checked. Wait for the result before cancelling.")
        payment.status, payment.failure_reason = "failed", "Booking cancelled before payment."
        payment.save(update_fields=["status", "failure_reason"])
        _log(payment, "cancelled", booking.customer)
    booking.status = "cancelled"
    booking.save(update_fields=["status", "updated_at"])
    return booking


# --- Finance side ------------------------------------------------------------------------------

@transaction.atomic
def record_receipt(officer, method, raw, amount, note="", ip=None, base_url=""):
    """Finance enters money they received. The receipt's payment is set if it matched."""
    if method not in MATCHED_METHODS:
        raise PaymentError("Choose MTN, Airtel or bank transfer.")
    txid = normalize_txid(method, raw)
    _one_at_a_time()
    if FinanceReceipt.objects.filter(method=method, transaction_id=txid).exists():
        raise PaymentError("This transaction ID was already entered.")
    try:
        with transaction.atomic():
            receipt = FinanceReceipt.objects.create(
                method=method, transaction_id=txid, amount=amount, note=note, entered_by=officer)
    except IntegrityError as exc:
        raise PaymentError("This transaction ID was already entered.") from exc
    payment = Payment.objects.select_for_update().filter(
        payment_method=method, transaction_id=txid, status="pending").first()
    if payment:
        _match(payment, receipt, ip, base_url)
    return receipt


def _match(payment, receipt, ip=None, base_url=""):
    """Verify the payment and spend the transaction ID, if the receipt covers it."""
    if receipt is None or receipt.payment_id:
        return False
    if receipt.amount < payment.amount:
        note = f"Received {receipt.amount:,.0f} of {payment.amount:,.0f} RWF"
        _log(payment, "amount_too_low", receipt.entered_by, note)
        _tell(payment, "We received less than the amount due",
              f"{note} for {payment.payment_number}. Please contact us so we can help.", base_url)
        return False
    receipt.payment, receipt.matched_at = payment, timezone.now()
    receipt.save(update_fields=["payment", "matched_at"])
    over = receipt.amount - payment.amount
    _settle(payment, receipt.entered_by, f"Overpaid by {over:,.0f} RWF" if over else "", ip, base_url)
    return True


def _settle(payment, officer, note="", ip=None, base_url=""):
    reason = closed_reason(payment)
    payment.status, payment.processed_by, payment.failure_reason = "success", officer, ""
    payment.save(update_fields=["status", "processed_by", "failure_reason", "paid_at"])
    _log(payment, "verified", officer, note)
    _audit(officer, "updated", payment, f"Verified payment {payment.payment_number}: {payment.amount:,.0f} RWF", ip)
    if reason:  # cancelled, or sold to someone else, while the money was on its way
        Refund.objects.create(payment=payment, amount=payment.amount, requested_by=payment.customer,
                              reason=f"{reason} The money arrived afterwards.")
        _log(payment, "refund_due", note=reason)
        _tell(payment, "Payment received, refund due", f"{reason} We will refund your {payment.amount:,.0f} RWF.",
              base_url)
        return
    if payment.booking_id:
        booking = Booking.objects.select_related("car").get(pk=payment.booking_id)
        refresh_booking_totals(booking)
        if booking.status == "pending":
            booking.status = "confirmed"
            booking.handled_by = booking.handled_by or officer
            booking.save()  # also marks the car as booked
    else:
        schedule = VisitSchedule.objects.select_related("car").get(pk=payment.schedule_id)
        schedule.fee_paid, schedule.confirmed_by = True, schedule.confirmed_by or officer
        if schedule.status == "pending":
            schedule.status = "confirmed"
        schedule.save()
    _tell(payment, "Payment verified", f"We received your {payment.amount:,.0f} RWF. Thank you.", base_url)


@transaction.atomic
def confirm_cash(payment, officer, ip=None, base_url=""):
    payment = _lock(payment)
    if payment.payment_method != "cash":
        raise PaymentError("Enter the transaction ID you received to verify this payment.")
    if payment.status != "pending":
        raise PaymentError("This payment is no longer open.")
    _settle(payment, officer, "Cash received in person", ip, base_url)
    return payment


@transaction.atomic
def reject_payment(payment, officer, reason, ip=None, base_url=""):
    payment = _lock(payment)
    reason = reason.strip()
    if payment.status != "pending":
        raise PaymentError("Only open payments can be rejected.")
    if not reason:
        raise PaymentError("Tell the customer why.")
    payment.status, payment.failure_reason, payment.processed_by = "failed", reason[:255], officer
    payment.save(update_fields=["status", "failure_reason", "processed_by"])
    _log(payment, "rejected", officer, reason)
    _audit(officer, "rejected", payment, f"Rejected payment {payment.payment_number}: {reason}", ip)
    _tell(payment, "Payment not verified", reason, base_url)
    return payment


@transaction.atomic
def complete_refund(refund, officer, reference="", ip=None, base_url=""):
    """Record a refund that finance already sent by hand."""
    refund = Refund.objects.select_for_update().select_related("payment").get(pk=refund.pk)
    if refund.status != "pending":
        raise PaymentError("This refund was already handled.")
    refund.status, refund.approved_by, refund.processed_at = "processed", officer, timezone.now()
    refund.save(update_fields=["status", "approved_by", "processed_at"])
    payment = _lock(refund.payment)
    if refund.amount >= payment.amount and payment.status == "success":
        payment.status = "refunded"
        payment.save(update_fields=["status"])
        if payment.booking_id:
            refresh_booking_totals(payment.booking)
    note = f"{refund.amount:,.0f} RWF" + (f", reference {reference}" if reference else "")
    _log(payment, "refunded", officer, note)
    _audit(officer, "updated", payment, f"Refunded {payment.payment_number}: {note}", ip)
    _tell(payment, "Refund sent", f"We sent back {note}.", base_url)
    return refund


def search_payments(stage="", text=""):
    qs = Payment.objects.select_related("customer", "booking__car", "schedule__car", "processed_by")
    opened = Q(status="pending")
    stages = {
        "checking": opened & ~Q(transaction_id=""),
        "sent": opened & Q(transaction_id="", sent_at__isnull=False),
        "to_pay": opened & Q(transaction_id="", sent_at__isnull=True),
        "success": Q(status="success"), "failed": Q(status="failed"), "refunded": Q(status="refunded"),
    }
    if stage in stages:
        qs = qs.filter(stages[stage])
    if text:
        qs = qs.filter(Q(payment_number__icontains=text) | Q(transaction_id__icontains=text)
                       | Q(customer__full_name__icontains=text) | Q(customer__phone__icontains=text))
    return qs
