import re
from datetime import date, time, timedelta
from unittest.mock import patch

from django.core import mail
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from homepage.models import (
    Booking, Car, CarBrand, CompanyCarOwner, CustomUser, Invoice, Payment, Refund, SiteSettings, SupportTicket, VisitSchedule)

from . import services
from .models import FinanceReceipt, PaymentEvent
from .services import PaymentError

MTN = "TxId: 12345678901"


def make(model, **values):
    """Create a row, filling required fields this test does not care about."""
    from django.db import models as m
    for f in model._meta.concrete_fields:
        if f.name in values or f.primary_key or f.has_default() or f.null or f.blank or getattr(f, "auto_now_add", False):
            continue
        if f.choices:
            values[f.name] = f.choices[0][0]
        elif isinstance(f, m.DateField):
            values[f.name] = date.today()
        elif isinstance(f, (m.IntegerField, m.DecimalField)):
            values[f.name] = 2020 if f.name == "year" else 1
        elif isinstance(f, m.CharField):
            values[f.name] = f"{model.__name__}{model.objects.count()}"[:f.max_length]
    return model.objects.create(**values)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])  # fast, tests only
class PaymentCase(TestCase):
    def setUp(self):
        SiteSettings.objects.create(payment_mtn_code="123456", payment_airtel_code="999", payment_wait_minutes=3)
        self.customer, self.other = [self.user(f"c{i}", "customer") for i in (1, 2)]
        self.officer = self.user("fin", "accountant")
        self.car = make(Car, owner=make(CompanyCarOwner), brand=make(CarBrand, name="Toyota"),
                        price=1_000_001, scheduling_fee=5000, status="available")
        whatsapp = patch("homepage.twilio_whatsapp.twilio_whatsapp_service.send_payment_confirmation", return_value=True)
        whatsapp.start()
        self.addCleanup(whatsapp.stop)

    def user(self, name, role):
        n = CustomUser.objects.count()
        return CustomUser.objects.create_user(f"{name}@example.com", "pass-12345", full_name=name, role=role,
                                              phone=f"+25078800000{n}")

    def book(self, user=None, kind="half", method="mtn_momo", name="book_car"):
        self.client.force_login(user or self.customer)
        r = self.client.post(reverse(f"homepage:{name}", args=[self.car.pk]), {
            "full_name": "A", "phone": "+250788123456", "payment_type": kind})
        self.assertEqual(r.status_code, 302)
        payment = Payment.objects.filter(customer=user or self.customer).first()
        if payment.payment_method != method:  # chosen on the payment page
            Payment.objects.filter(pk=payment.pk).update(payment_method=method)
            payment.refresh_from_db()
        return payment

    def send(self, payment):
        services.mark_sent(payment)
        Payment.objects.filter(pk=payment.pk).update(submit_allowed_at=timezone.now() - timedelta(seconds=1))

    def receive(self, amount=500_001, raw=MTN, method="mtn_momo"):
        return services.record_receipt(self.officer, method, raw, amount)


class RuleTests(PaymentCase):
    def test_booking_is_never_confirmed_without_payment(self):
        for name in ("book_car", "car_booking"):
            p = self.book(name=name)
            self.assertEqual((p.booking.status, p.booking.amount_paid, p.amount), ("pending", 0, 500_001))
        self.assertEqual(Booking.objects.count(), 1)  # the second attempt returns the open one

    def test_match_customer_first(self):
        p = self.book()
        self.send(p)
        services.submit_transaction_id(p, MTN)
        self.assertEqual(Payment.objects.get().stage, "checking")
        self.receive()
        self.check_verified(p)

    def test_match_finance_first(self):
        p = self.book()
        self.receive()
        self.send(p)
        services.submit_transaction_id(p, MTN)
        self.check_verified(p)

    def check_verified(self, p):
        p.refresh_from_db()
        self.car.refresh_from_db()
        self.assertEqual((p.status, p.processed_by, p.booking.status), ("success", self.officer, "confirmed"))
        self.assertEqual((p.booking.amount_paid, p.booking.remaining_balance), (500_001, 500_000))
        self.assertEqual(self.car.status, "booked")

    def test_wait_and_order_of_steps(self):
        p = self.book()
        with self.assertRaisesMessage(PaymentError, "Send the money first"):
            services.submit_transaction_id(p, MTN)
        services.mark_sent(p)
        with self.assertRaisesMessage(PaymentError, "wait until the timer"):
            services.submit_transaction_id(p, MTN)

    def test_too_little_or_wrong_network_does_not_verify(self):
        p = self.book()
        self.send(p)
        services.submit_transaction_id(p, MTN)
        self.receive(raw="FT12345678901", method="bank_transfer")
        self.receive(amount=500_000)
        p.refresh_from_db()
        self.assertEqual((p.status, p.booking.status), ("pending", "pending"))

    def test_transaction_id_is_spent_once(self):
        a = self.book()
        self.send(a)
        services.submit_transaction_id(a, MTN)
        b = self.book(self.other)
        self.send(b)
        with self.assertRaisesMessage(PaymentError, "cannot be used"):
            services.submit_transaction_id(b, MTN)
        self.receive()
        with self.assertRaisesMessage(PaymentError, "cannot be used"):
            services.submit_transaction_id(b, MTN)
        with self.assertRaisesMessage(PaymentError, "already entered"):
            self.receive()

    def test_second_buyer_gets_a_refund_not_the_car(self):
        a, b = self.book(), self.book(self.other)
        for p, raw in ((a, MTN), (b, "TxId: 99999999999")):
            self.send(p)
            services.submit_transaction_id(p, raw)
        self.receive()
        self.receive(raw="TxId: 99999999999")
        b.refresh_from_db()
        self.assertEqual((b.status, b.booking.status), ("success", "pending"))
        refund = Refund.objects.get(payment=b)
        services.complete_refund(refund, self.officer, "R1")
        b.refresh_from_db()
        self.assertEqual(b.status, "refunded")
        with self.assertRaises(PaymentError):
            services.complete_refund(refund, self.officer)

    def test_reject_retry_and_cancel(self):
        p = self.book()
        services.reject_payment(p, self.officer, "Not received")
        new = services.retry_payment(p)
        self.assertEqual((new.status, new.amount), ("pending", p.amount))
        self.assertEqual(services.retry_payment(p), new)
        services.cancel_booking(new.booking)
        with self.assertRaisesMessage(PaymentError, "cancelled"):
            services.retry_payment(p)

    def test_cannot_cancel_while_checking(self):
        p = self.book()
        services.mark_sent(p)
        with self.assertRaises(PaymentError):
            services.cancel_booking(p.booking)

    def test_remaining_balance(self):
        p = self.book(method="cash")
        services.confirm_cash(p, self.officer)
        rest = services.start_balance_payment(p.booking)
        self.assertEqual((rest.amount, rest.purpose), (500_000, "remaining_balance"))
        services.confirm_cash(rest, self.officer)
        self.assertEqual(Booking.objects.get().remaining_balance, 0)
        with self.assertRaises(PaymentError):
            services.start_balance_payment(p.booking)

    def test_method_without_code_is_refused(self):
        SiteSettings.objects.update(payment_airtel_code="")
        p = self.book(method="airtel_money")
        with self.assertRaisesMessage(PaymentError, "not set up"):
            services.mark_sent(p)

    def test_id_formats(self):
        n = services.normalize_txid
        self.assertEqual(n("mtn_momo", " *161* txid:12345678901*S*"), "12345678901")
        self.assertEqual(n("airtel_money", "*165* TID MP261226.1331.Q05033*S*"), "MP261226.1331.Q05033")
        self.assertEqual(n("bank_transfer", "ft 2636 1abc"), "FT26361ABC")
        for method, raw in (("mtn_momo", "12345678901"), ("airtel_money", "MP1"), ("bank_transfer", "a"), ("cash", "x")):
            with self.assertRaises(PaymentError):
                n(method, raw)

    def test_history_cannot_change(self):
        services.mark_sent(self.book())
        for change in (lambda q: q.update(note="x"), lambda q: q._raw_delete("default")):
            with self.assertRaises(DatabaseError), transaction.atomic():
                change(PaymentEvent.objects.all())


class PageTests(PaymentCase):
    def test_whole_flow_through_the_pages(self):
        p = self.book()
        page = reverse("payment:pay", args=[p.pk])
        self.assertContains(self.client.get(page), "*182*8*1*123456*500001#")
        self.assertContains(self.client.post(reverse("payment:sent", args=[p.pk]), follow=True), 'id="timer"')
        Payment.objects.update(submit_allowed_at=timezone.now())
        submit = reverse("payment:submit", args=[p.pk])
        self.assertContains(self.client.post(submit, {"transaction_id": "123"}, follow=True), "starting with TxId:")
        self.assertContains(self.client.post(submit, {"transaction_id": MTN}, follow=True), "Waiting for our finance")
        self.client.force_login(self.officer)
        r = self.client.post(reverse("payment:desk"), {
            "method": "mtn_momo", "transaction_id": MTN, "amount": "500001"}, follow=True)
        self.assertContains(r, "is verified")
        self.assertEqual(Invoice.objects.count(), 1)
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(page), "Download invoice")
        self.assertContains(self.client.get(reverse("homepage:booking_detail", args=[p.booking_id])), "Pay remaining balance")

    def test_panel_follows_the_chosen_method(self):
        SiteSettings.objects.update(payment_bank_name="Bank of Kigali", payment_account="000111")
        p = self.book()
        for method, text in (("mtn_momo", "MoMo Pay code"), ("airtel_money", "Airtel Money code"),
                             ("bank_transfer", "Bank of Kigali")):
            r = self.client.post(reverse("payment:method", args=[p.pk]), {"method": method}, follow=True)
            self.assertContains(r, f'class="wallet {method}"')
            self.assertContains(r, text)

    def test_visit_fee(self):
        self.client.force_login(self.customer)
        self.client.post(reverse("homepage:schedule_visit", args=[self.car.pk]), {
            "full_name": "A", "phone": "+250788123456", "visit_date": date.today() + timedelta(days=3),
            "visit_time": time(10), "district": "Gasabo"})
        p = Payment.objects.get()
        self.send(p)
        services.submit_transaction_id(p, MTN)
        self.receive(5000)
        visit = VisitSchedule.objects.get()
        self.assertEqual((visit.fee_paid, visit.status), (True, "confirmed"))
        self.assertEqual(self.client.get(reverse("homepage:schedule_detail", args=[visit.pk])).status_code, 200)

    def test_access(self):
        p = self.book()
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("payment:pay", args=[p.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("payment:sent", args=[p.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("payment:cancel_booking", args=[p.booking_id])).status_code, 404)
        for name, args in (("desk", []), ("desk_detail", [p.pk]), ("export", [])):
            self.assertRedirects(self.client.get(reverse(f"payment:{name}", args=args)), reverse("homepage:index"))
        self.client.post(reverse("payment:desk"), {"method": "mtn_momo", "transaction_id": MTN, "amount": "9999999"})
        self.assertFalse(FinanceReceipt.objects.exists())

    def test_old_confirm_button_needs_evidence(self):
        p = self.book()
        self.client.force_login(self.officer)
        for name in ("confirm_payment", "confirm_payment_dashboard"):
            r = self.client.post(reverse(f"homepage:{name}", args=[p.pk]))
            self.assertRedirects(r, reverse("payment:desk_detail", args=[p.pk]))
        p.refresh_from_db()
        self.assertEqual(p.status, "pending")
        Payment.objects.update(payment_method="cash")
        self.client.post(reverse("homepage:confirm_payment_dashboard", args=[p.pk]))
        p.refresh_from_db()
        self.assertEqual(p.status, "success")

    def test_sales_agent_does_not_confirm_unpaid_booking(self):
        p = self.book()
        self.client.force_login(self.user("sales", "sales_agent"))
        self.client.post(reverse("homepage:handle_booking", args=[p.booking_id]))
        self.assertEqual(Booking.objects.get().status, "pending")

    def test_staff_pages_and_csv(self):
        self.customer.full_name = "=HYPERLINK(1)"
        self.customer.save()
        self.book()
        admin = self.user("admin", "super_admin")
        for user in (self.officer, admin):
            self.client.force_login(user)
            for name in ("payment:desk", "homepage:dashboard", "homepage:profile"):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertContains(self.client.get(reverse("homepage:site_settings")), "payment_airtel_code")
        self.assertEqual(self.client.get(reverse("homepage:upload_car")).status_code, 200)
        self.assertContains(self.client.get(reverse("payment:export")), "'=HYPERLINK(1)")

    def test_no_page_asks_for_a_screenshot(self):
        self.client.force_login(self.customer)
        urls = [reverse(f"homepage:{n}") for n in ("index", "car_list", "make_book_visit")]
        for url in [*urls, reverse("homepage:car_detail", args=[self.car.pk])]:
            r = self.client.get(url)
            self.assertContains(r, "Continue to Payment")
            for word in ('type="file"', "creenshot", "MTN Code", "payment_method"):
                self.assertNotContains(r, word, msg_prefix=url)

    def test_support_ticket(self):
        self.client.force_login(self.customer)
        url = reverse("homepage:support")
        self.client.post(url, {"subject": "Help", "message": "I need help with my car"})
        ticket = SupportTicket.objects.get(submitted_by=self.customer)
        agent = self.user("agent", "customer_support")
        self.client.force_login(agent)
        self.client.post(reverse("homepage:reply_ticket", args=[ticket.pk]), {"message": "We can help"})
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(url), "We can help")
        self.assertContains(self.client.get(reverse("homepage:notifications_list")), "Answer to ticket")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(url), "I need help")
        self.assertEqual(self.client.post(reverse("homepage:support_reply", args=[ticket.pk]), {"message": "x"}).status_code, 404)

    def test_relist_login_and_reset_email(self):
        Car.objects.update(status="inactive")
        self.client.force_login(self.user("inv", "inventory_manager"))
        relist = reverse("homepage:inventory_return_to_market", args=[self.car.pk])
        self.assertContains(self.client.get(reverse("homepage:dashboard")), relist)
        self.client.post(relist)
        self.assertEqual(Car.objects.get().status, "available")
        self.client.logout()
        self.assertRedirects(self.client.get("/accounts/login/"), reverse("homepage:auth"))
        self.client.post(reverse("homepage:password_reset_request"), {"email": self.customer.email})
        link = re.search(r"http://testserver(/accounts/reset/\S+)", mail.outbox[0].body).group(1)
        self.assertEqual(self.client.get(link, follow=True).status_code, 200)

    def test_search_by_year_and_several_words(self):
        for q in (str(self.car.year), f"{self.car.title.split()[0]} {self.car.year}"):
            data = self.client.get(reverse("homepage:global_search"), {"q": q}).json()
            self.assertEqual(data["groups"][0]["items"][0]["title"], self.car.title)
        self.assertEqual(self.client.get(reverse("homepage:global_search"), {"q": "zzzz"}).json()["groups"], [])

    def guest_post(self, name, **extra):
        return self.client.post(reverse(f"homepage:{name}", args=[self.car.pk]), {
            "full_name": "Guest", "phone": "+250788999888", "email": self.customer.email, "payment_type": "half", **extra})

    def test_guest_books_pays_and_gets_the_invoice_without_signing_in(self):
        r = self.guest_post("book_car")
        payment = Payment.objects.get()
        url = reverse("payment:pay", args=[payment.pk])
        self.assertRedirects(r, url)
        self.assertTrue(payment.customer.is_guest)
        self.assertNotEqual(payment.customer, self.customer)  # same email, but not that account
        self.assertFalse(payment.customer.has_usable_password())
        self.guest_post("book_car")
        self.assertEqual(Payment.objects.count(), 1)  # same browser is not asked twice
        self.client.post(reverse("payment:sent", args=[payment.pk]))
        Payment.objects.update(submit_allowed_at=timezone.now() - timedelta(seconds=1))
        self.client.cookies.clear()  # another phone, only the link
        self.client.post(reverse("payment:submit", args=[payment.pk]), {"transaction_id": MTN})
        self.receive()
        payment.refresh_from_db()
        self.assertEqual(payment.status, "success")
        from payment.views import after_verified
        from django.test import RequestFactory
        after_verified(payment, self.officer, RequestFactory().get("/"))
        page = self.client.get(url)
        self.assertContains(page, "Pay the remaining")
        invoice = reverse("homepage:download_invoice", args=[Payment.objects.get().invoice.pk])
        self.assertContains(page, invoice)
        self.assertEqual(self.client.get(invoice)["Content-Type"], "application/pdf")
        self.client.post(reverse("payment:balance", args=[payment.booking_id]))
        self.assertEqual(Payment.objects.filter(purpose="remaining_balance").count(), 1)

    def test_guest_visit_and_cancel(self):
        day = (timezone.localdate() + timedelta(days=2)).isoformat()
        self.guest_post("schedule_visit", visit_date=day, visit_time="10:00", district="Gasabo")
        self.assertEqual(self.client.get(reverse("payment:pay", args=[Payment.objects.get().pk])).status_code, 200)
        self.guest_post("book_car")
        booking = Payment.objects.get(purpose="half_payment").booking
        r = self.client.post(reverse("payment:cancel_booking", args=[booking.pk]), follow=True)
        self.assertContains(r, "was cancelled")

    def test_signed_out_customer_can_pay_but_not_manage(self):
        payment = self.book()
        self.client.logout()
        r = self.client.get(reverse("payment:pay", args=[payment.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, self.customer.email)
        self.client.post(reverse("payment:sent", args=[payment.pk]))
        payment.refresh_from_db()
        self.assertEqual(payment.stage, "sent")
        self.assertEqual(self.client.post(reverse("payment:cancel_booking", args=[payment.booking_id])).status_code, 404)
        self.assertEqual(self.client.get(reverse("homepage:booking_detail", args=[payment.booking_id])).status_code, 302)

    def test_guest_limit_per_phone(self):
        for _ in range(7):
            self.client.cookies.clear()
            self.guest_post("book_car")
        self.assertEqual(Payment.objects.count(), 5)


class OldReceiptTests(PaymentCase):
    def status(self, path):
        with patch("E_marketing.urls.serve", return_value=HttpResponse("file")):
            return self.client.get(f"/media/{path}").status_code

    def test_only_finance_opens_old_receipts(self):
        self.assertEqual(self.status("car.jpg"), 200)
        for user in (None, self.customer):
            if user:
                self.client.force_login(user)
            for path in ("payments/a.jpg", "x/../payments/a.jpg", "/payments/a.jpg", "./payments/a.jpg",
                         "x%5C..%5Cpayments/a.jpg", "PAYMENTS/a.jpg"):
                self.assertEqual(self.status(path), 404, path)
        self.client.force_login(self.officer)
        self.assertEqual(self.status("payments/a.jpg"), 200)
