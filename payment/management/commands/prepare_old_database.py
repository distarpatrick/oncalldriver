"""Prepare a database made by the November 2026 version, so that "migrate" can update it.

That version changed the payment tables in its own way, and its first payment migration has the
same name as ours. This command corrects the migration list and lets the columns that are no longer
used stay empty. It deletes no customer data, and it does nothing on any other database.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.migrations.recorder import MigrationRecorder

OLD = [
    ("homepage", "0007_payment_bank_account_payment_payer_name_and_more"),
    ("homepage", "0008_backfill_payment_reference_codes"),
    ("homepage", "0009_default_site_settings"),
]
UNUSED = {
    "homepage_payment": ["payer_name", "provider_payload", "provider_reference", "provider_status", "reference_code"],
    "homepage_sitesettings": ["payment_airtel_phone"],
}


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        recorder = MigrationRecorder(connection)
        done = recorder.applied_migrations()
        if OLD[0] not in done:
            self.stdout.write("No old database to prepare.")
            return
        if connection.vendor != "postgresql":
            raise CommandError("Only a PostgreSQL database can be prepared.")
        with transaction.atomic(), connection.cursor() as cursor:
            for table, columns in UNUSED.items():
                found = {c.name for c in connection.introspection.get_table_description(cursor, table)}
                for column in found.intersection(columns):
                    cursor.execute(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" DROP NOT NULL')
            for app, name in OLD:
                recorder.record_unapplied(app, name)
            if "payment_paymentevent" not in connection.introspection.table_names(cursor):
                recorder.record_unapplied("payment", "0001_initial")
        self.stdout.write("The old database is ready to update.")
