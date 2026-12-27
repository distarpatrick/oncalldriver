from django.db import migrations

COLUMNS = "payment_id, action, transaction_id, note, actor_name, created_at"  # actor_id may become NULL


def add_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute(
        "CREATE FUNCTION payment_event_refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'payment history is append-only' USING ERRCODE = 'integrity_constraint_violation'; "
        "END $$")
    for name, event in (("no_update", f"UPDATE OF {COLUMNS}"), ("no_delete", "DELETE")):
        schema_editor.execute(
            f"CREATE TRIGGER payment_event_{name} BEFORE {event} ON payment_paymentevent "
            "FOR EACH ROW EXECUTE FUNCTION payment_event_refuse()")


def drop_triggers(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP FUNCTION IF EXISTS payment_event_refuse() CASCADE")


class Migration(migrations.Migration):
    dependencies = [("payment", "0002_append_only")]
    operations = [migrations.RunPython(add_triggers, drop_triggers)]
