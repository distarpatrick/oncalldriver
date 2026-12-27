from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from homepage import insights
from homepage.models import (Booking, Car, CarBrand, CompanyCarOwner, CarView, CustomUser, Payment, SupportTicket,
                             VisitSchedule)

ROLES = ("super_admin", "admin", "manager", "marketer", "sales_agent", "accountant", "inventory_manager",
         "customer_support")


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class DashboardTests(TestCase):
    def setUp(self):
        self.staff = {r: self.user(r) for r in ROLES}
        self.customer = self.user("customer")
        owner = CompanyCarOwner.objects.create(full_name="Owner")
        self.car = Car.objects.create(owner=owner, brand=CarBrand.objects.create(name="Toyota"), title="Rav4", model="R",
                                      year=2020, price=9_000_000, status="available", description="x",
                                      uploaded_by=self.staff["marketer"], registration_plate="RAA 001 A")
        self.booking = Booking.objects.create(car=self.car, customer=self.customer, payment_type="full",
                                              total_price=9_000_000, status="confirmed")
        self.payment(5000, 0)
        self.payment(2000, 40)

    def user(self, role):
        n = CustomUser.objects.count()
        return CustomUser.objects.create_user(f"{role}@example.com", "x", full_name=role, role=role,
                                              phone=f"+25078800000{n}")

    def payment(self, amount, days_ago, status="success"):
        return Payment.objects.create(booking=self.booking, customer=self.customer, amount=amount, status=status,
                                      payment_method="cash", purpose="full_payment",
                                      paid_at=timezone.now() - timedelta(days=days_ago))

    def test_every_role_and_period_opens(self):
        VisitSchedule.objects.create(car=self.car, customer=self.customer, visit_date=timezone.localdate(),
                                     visit_time="10:00", location="Kigali", district="Gasabo")
        for role, user in self.staff.items():
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse("homepage:dashboard")), 'id="ovData"', count=1, msg_prefix=role)
            for days in (7, 90, 365, "bad"):
                r = self.client.get(reverse("homepage:dashboard_overview"), {"days": days})
                self.assertEqual(r.status_code, 200)

    def test_customers_and_guests_are_kept_out(self):
        url = reverse("homepage:dashboard_overview")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_revenue_is_only_verified_money_and_compared_with_the_period_before(self):
        self.payment(900, 0, status="pending")
        for days in (7, 30, 365):
            numbers, labels = insights.performance(self.staff["accountant"], days)
            self.assertEqual(numbers[0]["total"], 7000 if days == 365 else 5000)
            self.assertEqual(sum(numbers[0]["values"]), numbers[0]["total"])
            self.assertEqual(len(numbers[0]["values"]), len(labels))
        self.assertEqual(insights.performance(self.staff["accountant"], 30)[0][0]["change"], {"text": "150%", "way": "up"})

    def test_money_is_hidden_from_roles_without_finance_work(self):
        for role in ("marketer", "inventory_manager", "customer_support"):
            self.client.force_login(self.staff[role])
            r = self.client.get(reverse("homepage:dashboard_overview"))
            self.assertNotContains(r, "revenue")
            self.assertNotContains(r, "Verify payments")

    def test_todo_only_shows_real_work(self):
        titles = lambda role: [t["title"] for t in insights.todo(self.staff[role])]
        self.assertNotIn("Verify payments", titles("accountant"))
        p = self.payment(100, 0, status="pending")
        Payment.objects.filter(pk=p.pk).update(transaction_id="123456789", sent_at=timezone.now())
        SupportTicket.objects.create(submitted_by=self.customer, subject="Help", message="m", priority="urgent")
        self.assertEqual(titles("accountant")[0], "Verify payments")
        self.assertIn("Urgent tickets", titles("customer_support"))
        self.assertIn("Paid bookings without an agent", titles("sales_agent"))

    def test_tips_and_listing_quality(self):
        CarBrand.objects.create(name="Toyata")
        cheap = Car.objects.create(owner=self.car.owner, title="Cheap", model="C", year=2020, price=600, description="x",
                                   status="available", registration_plate="RAA 002 A",
                                   uploaded_by=self.staff["marketer"])
        Car.objects.create(owner=self.car.owner, title="Other", model="O", year=2020, price=5_000_000, description="x",
                           status="available", registration_plate="RAA 003 A")
        CarView.objects.bulk_create([CarView(car=cheap) for _ in range(6)])
        text = " ".join(t["text"] for t in insights.tips(self.staff["super_admin"], 30))
        for part in ("Cheap was viewed 6 times", "missing zeros", "look like the same"):
            self.assertIn(part, text)
        self.assertEqual(insights.listing_quality(self.staff["super_admin"])[0]["car"], cheap)
        self.assertEqual([r["car"] for r in insights.listing_quality(self.staff["marketer"])], [cheap])
