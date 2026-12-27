"""The live overview at the top of every staff dashboard: trends, to-do list, visits and tips.

Everything is counted from the database when the page is opened. Each role only gets what it works with.
"""
from datetime import datetime, time, timedelta
from difflib import SequenceMatcher
from itertools import combinations

from django.conf import settings
from django.db.models import Count, Min, Q, Sum
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils import timezone

from .models import (Booking, Car, CarBrand, CarView, CustomUser, Payment, Refund, SiteMessage, SiteSettings,
                     SupportTicket, VisitSchedule)

PERIODS = {7: "7 days", 30: "30 days", 90: "90 days", 365: "12 months"}
ADMINS = {"super_admin", "admin"}
LOW_PRICE = 500_000       # RWF. A car below this was probably typed without all its zeros
STALE_DAYS = 60
LIVE = ("available", "scheduled")
GUEST = "@guest.invalid"


def period_days(value):
    try:
        return int(value) if int(value) in PERIODS else 30
    except (TypeError, ValueError):
        return 30


def rwf(amount):
    return f"{int(amount or 0):,} RWF"


def plural(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def _day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min))


# --- Numbers and chart ---------------------------------------------------------------------------

def _metrics(user):
    """(key, label, icon, queryset, date field, field to add up or None) for this role."""
    role = user.role
    paid = Payment.objects.filter(status="success")
    revenue = ("revenue", "Verified revenue", "fa-sack-dollar", paid, "paid_at", "amount")
    bookings = ("bookings", "Bookings", "fa-file-signature", Booking.objects.all(), "created_at", None)
    visits = ("visits", "Visit requests", "fa-calendar-check", VisitSchedule.objects.all(), "created_at", None)
    views = ("views", "Car views", "fa-eye", CarView.objects.all(), "viewed_at", None)
    customers = ("customers", "New accounts", "fa-user-plus", CustomUser.objects.filter(role="customer").exclude(
        email__endswith=GUEST), "date_joined", None)
    if role in ADMINS or role == "manager":
        return [revenue, bookings, visits, views, customers]
    if role == "accountant":
        return [revenue, ("payments", "Payments verified", "fa-circle-check", paid, "paid_at", None), bookings,
                ("refunds", "Refund requests", "fa-rotate-left", Refund.objects.all(), "created_at", None)]
    if role == "sales_agent":
        mine = Booking.objects.filter(handled_by=user)
        return [bookings, visits, ("mine", "Bookings I handle", "fa-handshake", mine, "created_at", None),
                ("revenue", "My verified revenue", "fa-sack-dollar", paid.filter(booking__handled_by=user), "paid_at",
                 "amount")]
    if role == "marketer":
        return [("views", "Views of my cars", "fa-eye", CarView.objects.filter(car__uploaded_by=user), "viewed_at", None),
                ("bookings", "Bookings of my cars", "fa-file-signature", Booking.objects.filter(car__uploaded_by=user),
                 "created_at", None),
                ("uploads", "Cars I uploaded", "fa-cloud-arrow-up", Car.objects.filter(uploaded_by=user), "created_at",
                 None)]
    if role == "inventory_manager":
        return [("added", "Cars added", "fa-car-side", Car.objects.all(), "created_at", None), views, bookings, visits]
    return [("tickets", "New tickets", "fa-ticket", SupportTicket.objects.all(), "created_at", None),
            ("resolved", "Tickets resolved", "fa-circle-check", SupportTicket.objects.all(), "resolved_at", None),
            ("messages", "Site messages", "fa-envelope", SiteMessage.objects.all(), "created_at", None), visits]


def _buckets(first, today, days):
    """Days for a week or month, weeks for 90 days, calendar months for a year."""
    if days <= 30:
        return [(d, d.strftime("%d %b")) for d in (first + timedelta(n) for n in range(days))]
    if days == 90:
        return [(d, d.strftime("%d %b")) for d in (first + timedelta(n) for n in range(0, days, 7))]
    months, day = [], first
    while day <= today:
        months.append((day, day.strftime("%b %Y")))
        day = (day.replace(day=1) + timedelta(32)).replace(day=1)
    return months


def _change(now, before):
    if not before:
        return {"text": "New" if now else "No change", "way": "up" if now else "flat"}
    percent = round((now - before) * 100 / before)
    if percent == 0:
        return {"text": "No change", "way": "flat"}
    return {"text": f"{abs(percent)}%", "way": "up" if percent > 0 else "down"}


def performance(user, days):
    today = timezone.localdate()
    first = today - timedelta(days - 1)
    buckets = _buckets(first, today, days)
    starts = [b[0] for b in buckets]
    result = []
    for key, label, icon, qs, field, add in _metrics(user):
        measure = Sum(add) if add else Count("pk")
        qs = qs.order_by()
        by_day = dict(qs.filter(**{f"{field}__gte": _day_start(first)}).annotate(day=TruncDate(field))
                      .values_list("day").annotate(n=measure))
        before = qs.filter(**{f"{field}__gte": _day_start(first - timedelta(days)),
                              f"{field}__lt": _day_start(first)}).aggregate(n=measure)["n"] or 0
        values = [0] * len(starts)
        for day, n in by_day.items():
            i = max((i for i, s in enumerate(starts) if s <= day), default=0)
            values[i] += int(n or 0)
        total, before = sum(values), int(before)
        result.append({"key": key, "label": label, "icon": icon, "money": bool(add), "values": values, "total": total,
                       "total_text": rwf(total) if add else f"{total:,}",
                       "before_text": rwf(before) if add else f"{before:,}", "change": _change(total, before)})
    return result, [b[1] for b in buckets]


def journey(days):
    """How far interest in the cars went during the period."""
    since = _day_start(timezone.localdate() - timedelta(days - 1))
    booked = Booking.objects.filter(created_at__gte=since)
    steps = [("Car views", CarView.objects.filter(viewed_at__gte=since).count()),
             ("Visit requests", VisitSchedule.objects.filter(created_at__gte=since).count()),
             ("Bookings", booked.count()),
             ("Paid bookings", booked.filter(status__in=("confirmed", "completed")).count()),
             ("Cars sold", booked.filter(status="completed").count())]
    top = max(n for _, n in steps) or 1
    return [{"label": label, "n": n, "width": max(round(n * 100 / top), 1 if n else 0)} for label, n in steps]


# --- What needs doing ----------------------------------------------------------------------------

def _ago(moment):
    if not moment:
        return ""
    minutes = int((timezone.now() - moment).total_seconds() // 60)
    if minutes < 60:
        return f"oldest {plural(max(minutes, 1), 'minute')} ago"
    if minutes < 60 * 48:
        return f"oldest {plural(minutes // 60, 'hour')} ago"
    return f"oldest {plural(minutes // 1440, 'day')} ago"


def todo(user):
    from payment.models import FinanceReceipt

    role, today, items = user.role, timezone.localdate(), []
    home = reverse("homepage:dashboard")
    admin, desk = role in ADMINS, reverse("payment:desk")

    def add(level, icon, n, title, note, url):
        if n:
            items.append({"level": level, "icon": icon, "n": n, "title": title, "note": note, "url": url})

    def waiting(qs, field="created_at"):
        found = qs.order_by().aggregate(n=Count("pk"), old=Min(field))
        return found["n"], _ago(found["old"])

    if admin or role in ("accountant", "manager"):
        pending = Payment.objects.filter(status="pending")
        n, old = waiting(pending.exclude(transaction_id=""), "sent_at")
        add("critical", "fa-money-check-dollar", n, "Verify payments", f"Customers sent their transaction ID, {old}",
            f"{desk}?stage=checking")
        n, old = waiting(FinanceReceipt.objects.filter(payment=None))
        add("warning", "fa-link-slash", n, "Money without a match", f"Received, but no customer entered the ID, {old}",
            desk)
        n, old = waiting(Refund.objects.filter(status="pending"))
        add("critical", "fa-rotate-left", n, "Refunds to pay back", old.capitalize(), desk)
        owed = Booking.objects.filter(status="confirmed", remaining_balance__gt=0).aggregate(
            n=Count("pk"), total=Sum("remaining_balance"))
        add("info", "fa-hand-holding-dollar", owed["n"], "Balances to collect",
            f"{rwf(owed['total'])} still to be paid on confirmed bookings", f"{desk}?stage=to_pay")
    if admin or role == "inventory_manager":
        n, old = waiting(Car.objects.filter(status="pending"))
        add("warning", "fa-car-side", n, "Cars to approve", old.capitalize(),
            home + ("#pending-approval" if admin else "#full-inventory"))
    if admin or role == "sales_agent":
        n, old = waiting(Booking.objects.filter(status="confirmed", handled_by=None))
        add("warning", "fa-handshake", n, "Paid bookings without an agent", old.capitalize(),
            home + ("#booked-cars" if admin else "#unhandled-bookings"))
    if admin or role in ("manager", "sales_agent", "customer_support"):
        n = VisitSchedule.objects.filter(visit_date=today, status__in=("pending", "confirmed", "rescheduled")).count()
        add("critical", "fa-calendar-day", n, "Visits today", "Call the customers to confirm the time",
            f"{home}#visits")
    if role == "customer_support" or user.is_superuser:
        support = role == "customer_support"
        tickets = home + "#supp-open" if support else reverse("admin:homepage_supportticket_changelist")
        open_tickets = SupportTicket.objects.filter(status__in=("open", "in_progress"))
        n, old = waiting(open_tickets.filter(priority="urgent"))
        add("critical", "fa-triangle-exclamation", n, "Urgent tickets", old.capitalize(), tickets)
        n, old = waiting(open_tickets.filter(assigned_to=None))
        add("warning", "fa-ticket", n, "Tickets nobody has taken", old.capitalize(), tickets)
    if role in ("customer_support", "manager") or user.is_superuser:
        n, old = waiting(SiteMessage.objects.filter(status="unread"))
        add("info", "fa-envelope", n, "Unread site messages", old.capitalize(), {
            "customer_support": home + "#supp-messages", "manager": home + "#recent-customer-messages",
        }.get(role) or reverse("admin:homepage_sitemessage_changelist"))
    if role == "marketer":
        n = Car.objects.filter(uploaded_by=user, status="rejected").count()
        add("warning", "fa-ban", n, "Rejected cars", "See what is missing and upload again", home + "#my-car-listings")
    if admin:
        site = SiteSettings.objects.first()
        missing = [label for label, empty in (
            ("Airtel code", not (site and site.payment_airtel_code)), ("bank name", not (site and site.payment_bank_name)),
            ("real bank account", not site or (site.payment_account or "") in ("", "123456789")),
        ) if empty]
        add("warning", "fa-gear", len(missing), "Finish the payment settings", "Missing: " + ", ".join(missing),
            reverse("homepage:site_settings"))
        if not getattr(settings, "EMAIL_HOST", ""):
            add("info", "fa-at", 1, "Email is not set up", "Password reset emails are not sent yet. See README.md",
                reverse("homepage:site_settings"))
    order = {"critical": 0, "warning": 1, "info": 2}
    return sorted(items, key=lambda i: order[i["level"]])


# --- Visits --------------------------------------------------------------------------------------

def agenda():
    today = timezone.localdate()
    visits = VisitSchedule.objects.filter(
        visit_date__range=(today, today + timedelta(6)), status__in=("pending", "confirmed", "rescheduled"),
    ).select_related("car", "customer").order_by("visit_date", "visit_time")
    days = [{"date": today + timedelta(n), "visits": []} for n in range(7)]
    for visit in visits:
        days[(visit.visit_date - today).days]["visits"].append(visit)
    return days


# --- Listing quality and tips --------------------------------------------------------------------

def _cars_for(user):
    cars = Car.objects.filter(status__in=(*LIVE, "pending"))
    return cars.filter(uploaded_by=user) if user.role == "marketer" else cars


def listing_quality(user):
    """A score out of 100 for each live or waiting car, with what would raise it. Lowest first."""
    cars = _cars_for(user).select_related("brand").annotate(
        n_photos=Count("photos", distinct=True), n_videos=Count("videos", distinct=True))
    rows = []
    for car in cars:
        checks = [(25, car.n_photos >= 4, f"Add photos ({car.n_photos} of 4)"),
                  (15, car.n_photos >= 1, "Add a first photo"),
                  (10, car.n_videos >= 1, "Add a video"),
                  (20, len(car.description or "") >= 80, "Write a longer description"),
                  (10, bool((car.features_summary or "").strip()), "List the features"),
                  (20, car.price >= LOW_PRICE, f"Check the price ({rwf(car.price)})")]
        score = sum(points for points, ok, _ in checks if ok)
        if score < 100:
            rows.append({"car": car, "score": score, "level": "low" if score < 50 else "mid" if score < 80 else "good",
                         "fixes": [text for _, ok, text in checks if not ok][:3]})
    return sorted(rows, key=lambda r: r["score"])[:6]


def tips(user, days):
    role, found = user.role, []
    since = timezone.now() - timedelta(days)
    sells = role in ADMINS or role in ("manager", "marketer", "inventory_manager")
    if sells:
        cars = _cars_for(user).filter(status__in=LIVE)
        hot = cars.filter(bookings=None).annotate(
            seen=Count("view_logs", filter=Q(view_logs__viewed_at__gte=since), distinct=True)).filter(
            seen__gte=5).order_by("-seen").first()
        if hot:
            found.append(("fa-fire", f"{hot.title[:60]} was viewed {hot.seen} times but never booked. Try a better "
                          "price, more photos or a promotion.", reverse("homepage:car_detail", args=[hot.pk])))
        old = cars.filter(bookings=None, created_at__lt=timezone.now() - timedelta(STALE_DAYS)).count()
        if old:
            found.append(("fa-hourglass-half", f"{plural(old, 'car has', 'cars have')} been listed for more than "
                          f"{STALE_DAYS} days without a booking. Refresh the photos or review the price.", ""))
        cheap = cars.filter(price__lt=LOW_PRICE).count()
        if cheap:
            found.append(("fa-tag", f"{plural(cheap, 'live car is', 'live cars are')} priced under {rwf(LOW_PRICE)}. "
                          "Check for missing zeros.", ""))
    if role in ADMINS or role == "inventory_manager":
        names = list(CarBrand.objects.values_list("name", flat=True)[:200])
        twins = [(a, b) for a, b in combinations(names, 2) if a.strip().lower() != b.strip().lower()
                 and SequenceMatcher(None, a.strip().lower(), b.strip().lower()).ratio() >= .8]
        if twins:
            a, b = twins[0]
            found.append(("fa-clone", f"The brands \"{a}\" and \"{b}\" look like the same one. Customers who filter by "
                          "brand will miss some cars.",
                          reverse("admin:homepage_carbrand_changelist") if user.is_superuser else ""))
    if role in ADMINS or role in ("manager", "accountant", "sales_agent"):
        booked = Booking.objects.filter(created_at__gte=since)
        total, paid = booked.count(), booked.filter(status__in=("confirmed", "completed")).count()
        if total >= 3:
            found.append(("fa-percent", f"{round(paid * 100 / total)}% of the {total} bookings in this period were paid."
                          + (" Call customers who booked and did not pay." if paid * 2 < total else ""), ""))
    if role in ADMINS or role in ("manager", "accountant"):
        today = timezone.localdate()
        month = Payment.objects.filter(status="success", paid_at__gte=_day_start(today.replace(day=1))).aggregate(
            n=Sum("amount"))["n"] or 0
        if month and today.day >= 5:
            length = ((today.replace(day=1) + timedelta(32)).replace(day=1) - timedelta(1)).day
            found.append(("fa-chart-line", f"{rwf(month)} verified this month. At this pace the month ends near "
                          f"{rwf(month * length / today.day)}.", ""))
    return [{"icon": i, "text": t, "url": u} for i, t, u in found[:5]]


def overview(user, days):
    role = user.role
    numbers, labels = performance(user, days)
    team = role in ADMINS or role == "manager"
    return {
        "days": days, "periods": PERIODS.items(), "metrics": numbers, "can_export": team,
        "chart": {"labels": labels, "metrics": [{k: m[k] for k in ("key", "label", "money", "values")} for m in numbers]},
        "journey": journey(days) if team or role == "sales_agent" else [],
        "todo": todo(user),
        "agenda": agenda() if team or role in ("sales_agent", "customer_support") else [],
        "quality": listing_quality(user) if team or role in ("marketer", "inventory_manager") else [],
        "tips": tips(user, days),
        "updated": timezone.now(),
    }
