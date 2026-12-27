import csv
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from homepage.models import Booking, Payment, Refund

from . import services
from .models import FinanceReceipt
from .services import PaymentError


def base_url(request):
    return request.build_absolute_uri("/").rstrip("/")


def is_finance(user):
    return user.role in services.FINANCE_ROLES


def finance_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_finance(request.user):
            messages.error(request, "You don't have permission to access that page.")
            return redirect("homepage:index")
        return view(request, *args, **kwargs)
    return wrapped


def after_verified(payment, officer, request):
    """Invoice and WhatsApp message. Runs after the money is safely recorded.

    Returns whether the WhatsApp message went out."""
    from homepage.twilio_whatsapp import twilio_whatsapp_service
    from homepage.views import _ensure_invoice_for_payment

    payment.refresh_from_db()
    if payment.refunds.exists():
        return True
    _ensure_invoice_for_payment(payment, officer, request=request)
    return twilio_whatsapp_service.send_payment_confirmation(payment, request=request)


# --- Customer ----------------------------------------------------------------------------------

def _mine(request, pk):
    """The private payment link works without signing in, and always for a guest's payment.

    A signed-in customer gets 404 for another customer's payment, as if it did not exist."""
    payment = get_object_or_404(
        Payment.objects.select_related("booking__car", "schedule__car", "customer"), pk=pk)
    if request.user.is_authenticated and not payment.customer.is_guest and payment.customer != request.user:
        raise Http404
    return payment


def _my_booking(request, pk):
    booking = get_object_or_404(Booking.objects.select_related("customer"), pk=pk)
    if not booking.customer.is_guest and booking.customer != request.user:
        raise Http404
    return booking


def _booking_page(booking):
    """Guests have no booking page, so they return to their payment."""
    if booking.customer.is_guest:
        return redirect("payment:pay", pk=booking.payments.order_by("-created_at").first().pk)
    return redirect("homepage:booking_detail", pk=booking.pk)


@require_GET
def pay(request, pk):
    if request.user.is_authenticated and is_finance(request.user) and not Payment.objects.filter(pk=pk, customer=request.user).exists():
        return redirect("payment:desk_detail", pk=pk)
    payment = _mine(request, pk)
    wait = 0
    if payment.stage == "sent":
        wait = max(0, int((payment.submit_allowed_at - timezone.now()).total_seconds()) + 1)
    return render(request, "payment/pay.html", {
        "payment": payment,
        "guest": payment.customer.is_guest,
        "look": services.pay_details(payment.payment_method, payment.amount),
        "methods": [services.pay_details(m, payment.amount) for m in services.LOOK],
        "closed_reason": services.closed_reason(payment) if payment.stage in ("to_pay", "failed") else "",
        "refund": payment.refunds.first(),
        "wait_seconds": wait,
        "wait_minutes": services.wait_minutes(),
    })


def _step(request, pk, action):
    """Run one customer step and return to the payment page."""
    payment = _mine(request, pk)
    try:
        payment = action(payment) or payment
    except PaymentError as exc:
        messages.error(request, str(exc))
    return redirect("payment:pay", pk=payment.pk)


@require_POST
def change_method(request, pk):
    return _step(request, pk, lambda p: services.change_method(p, request.POST.get("method", "")))


@require_POST
def sent(request, pk):
    return _step(request, pk, lambda p: services.mark_sent(p, base_url(request)))


@require_POST
def submit(request, pk):
    def action(payment):
        payment = services.submit_transaction_id(
            payment, request.POST.get("transaction_id", "")[:80], base_url(request))
        if payment.status == "success":
            after_verified(payment, payment.processed_by, request)
        return payment
    return _step(request, pk, action)


@require_POST
def retry(request, pk):
    return _step(request, pk, services.retry_payment)


@require_GET
def status(request, pk):
    return JsonResponse({"stage": _mine(request, pk).stage})


@require_POST
def balance(request, pk):
    booking = _my_booking(request, pk)
    try:
        return redirect("payment:pay", pk=services.start_balance_payment(booking).pk)
    except PaymentError as exc:
        messages.error(request, str(exc))
        return _booking_page(booking)


@require_POST
def cancel_booking(request, pk):
    booking = _my_booking(request, pk)
    try:
        services.cancel_booking(booking)
        messages.success(request, f"Booking {booking.booking_number} was cancelled.")
    except PaymentError as exc:
        messages.error(request, str(exc))
    return _booking_page(booking)


# --- Finance -----------------------------------------------------------------------------------

STAGES = [("", "All"), ("checking", "To verify"), ("sent", "Money sent"), ("to_pay", "Not paid yet"),
          ("success", "Verified"), ("failed", "Rejected"), ("refunded", "Refunded")]


def _record(request):
    """Handle the 'money received' form. Returns the matched payment, if any."""
    try:
        amount = Decimal(request.POST.get("amount", "").replace(",", "").strip())
        if not amount.is_finite() or not 1 <= amount < Decimal(10) ** 13:
            raise InvalidOperation
    except InvalidOperation:
        messages.error(request, "Enter the amount you received in RWF.")
        return None
    try:
        receipt = services.record_receipt(
            request.user, request.POST.get("method", ""), request.POST.get("transaction_id", "")[:80], amount,
            request.POST.get("note", "").strip()[:160], request.META.get("REMOTE_ADDR"), base_url(request))
    except PaymentError as exc:
        messages.error(request, str(exc))
        return None
    if receipt.payment is None:
        waiting = Payment.objects.filter(
            payment_method=receipt.method, transaction_id=receipt.transaction_id, status="pending").first()
        if waiting:
            messages.warning(request, f"Saved, but {receipt.amount:,.0f} RWF is less than the {waiting.amount:,.0f} "
                                      f"RWF due for {waiting.payment_number}. It is not verified.")
        else:
            messages.info(request, "Saved. No customer has entered this ID yet. It is matched by itself when they do.")
        return None
    payment = receipt.payment
    if not after_verified(payment, request.user, request):
        messages.warning(request, "The WhatsApp confirmation could not be sent. Please check the Twilio settings.")
    if payment.refunds.exists():
        messages.warning(request, f"{payment.payment_number} matched, but there is nothing left to pay for. "
                                  "A refund is due.")
    else:
        messages.success(request, f"Matched. Payment {payment.payment_number} is verified.")
    return payment


@finance_required
def desk(request):
    if request.method == "POST":
        payment = _record(request)
        return redirect("payment:desk_detail", pk=payment.pk) if payment else redirect("payment:desk")
    stage, text = request.GET.get("stage", ""), request.GET.get("q", "").strip()
    page = Paginator(services.search_payments(stage, text), 15).get_page(request.GET.get("page"))
    totals = Payment.objects.aggregate(
        checking=Count("id", filter=Q(status="pending") & ~Q(transaction_id="")),
        sent=Count("id", filter=Q(status="pending", transaction_id="", sent_at__isnull=False)),
        verified=Sum("amount", filter=Q(status="success")))
    unmatched = FinanceReceipt.objects.filter(payment=None).select_related("entered_by")
    return render(request, "payment/desk.html", {
        "page": page, "stages": STAGES, "stage": stage, "q": text, "totals": totals,
        "receipt_methods": FinanceReceipt.METHOD_CHOICES,
        "unmatched": unmatched[:20], "unmatched_count": unmatched.count(),
        "refunds": Refund.objects.filter(status="pending").select_related("payment__customer"),
    })


@finance_required
def desk_detail(request, pk):
    payment = get_object_or_404(
        Payment.objects.select_related("customer", "booking__car", "schedule__car", "processed_by"), pk=pk)
    if request.method == "POST":
        _record(request)
        return redirect("payment:desk_detail", pk=pk)
    return render(request, "payment/desk_detail.html", {
        "payment": payment, "events": payment.events.all(),
        "receipt": FinanceReceipt.objects.filter(payment=payment).select_related("entered_by").first(),
        "refund": payment.refunds.filter(status="pending").first(),
        "look": services.pay_details(payment.payment_method, payment.amount),
    })


@finance_required
@require_POST
def reject(request, pk):
    payment = get_object_or_404(Payment, pk=pk)
    try:
        services.reject_payment(payment, request.user, request.POST.get("reason", ""),
                                request.META.get("REMOTE_ADDR"), base_url(request))
        messages.success(request, f"Payment {payment.payment_number} was rejected and the customer was told why.")
    except PaymentError as exc:
        messages.error(request, str(exc))
    return redirect("payment:desk_detail", pk=pk)


def _cell(value):
    """Names are typed by customers: stop a spreadsheet from running them as formulas."""
    text = str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@finance_required
@require_GET
def export_csv(request):
    response = HttpResponse("\ufeff", content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="payments-{timezone.localdate()}.csv"'
    out = csv.writer(response)
    out.writerow(["Payment", "Customer", "Phone", "Purpose", "Method", "Amount RWF", "Status", "Transaction ID",
                  "Created", "Paid", "Processed by"])
    rows = services.search_payments(request.GET.get("stage", ""), request.GET.get("q", "").strip())
    for p in rows:
        out.writerow([_cell(v) for v in (
            p.payment_number, p.customer.full_name, p.customer.phone, p.get_purpose_display(),
            p.get_payment_method_display(), int(p.amount), p.stage_label, p.transaction_id,
            f"{p.created_at:%Y-%m-%d %H:%M}", f"{p.paid_at:%Y-%m-%d %H:%M}" if p.paid_at else "",
            p.processed_by.full_name if p.processed_by else "")])
    return response
