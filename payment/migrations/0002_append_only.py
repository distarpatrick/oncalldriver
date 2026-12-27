from django.db import migrations

COLUMNS = "payment_id, action, transaction_id, note, actor_name, created_at"  # actor_id may become NULL


def add_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != "sqlite":
        return  # on another database, add equivalent triggers there
    for name, event in (("no_update", f"UPDATE OF {COLUMNS}"), ("no_delete", "DELETE")):
        schema_editor.execute(
            f"CREATE TRIGGER payment_event_{name} BEFORE {event} ON payment_paymentevent "
            "BEGIN SELECT RAISE(ABORT, 'payment history is append-only'); END")


def drop_triggers(apps, schema_editor):
    if schema_editor.connection.vendor == "sqlite":
        for name in ("no_update", "no_delete"):
            schema_editor.execute(f"DROP TRIGGER IF EXISTS payment_event_{name}")


class Migration(migrations.Migration):
    dependencies = [("payment", "0001_initial")]
    operations = [migrations.RunPython(add_triggers, drop_triggers)]
