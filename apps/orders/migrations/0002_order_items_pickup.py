from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def backfill_pickup_coordinates(apps, schema_editor):
    Order = apps.get_model("orders", "Order")
    Restaurant = apps.get_model("accounts", "Restaurant")
    alias = schema_editor.connection.alias
    restaurant = Restaurant.objects.using(alias).filter(pk=OuterRef("restaurant_id"))
    Order.objects.using(alias).update(
        pickup_lat=Subquery(restaurant.values("lat")[:1]),
        pickup_lng=Subquery(restaurant.values("lng")[:1]),
    )


class Migration(migrations.Migration):
    dependencies = [("orders", "0001_initial")]

    operations = [
        migrations.AddField(model_name="order", name="items", field=models.JSONField(default=list)),
        migrations.AddField(model_name="order", name="pickup_lat", field=models.FloatField(null=True)),
        migrations.AddField(model_name="order", name="pickup_lng", field=models.FloatField(null=True)),
        migrations.RunPython(backfill_pickup_coordinates, migrations.RunPython.noop),
        migrations.AlterField(model_name="order", name="pickup_lat", field=models.FloatField()),
        migrations.AlterField(model_name="order", name="pickup_lng", field=models.FloatField()),
        migrations.AddConstraint(model_name="order", constraint=models.CheckConstraint(
            condition=models.Q(pickup_lat__gte=-90, pickup_lat__lte=90), name="order_valid_pickup_lat")),
        migrations.AddConstraint(model_name="order", constraint=models.CheckConstraint(
            condition=models.Q(pickup_lng__gte=-180, pickup_lng__lte=180), name="order_valid_pickup_lng")),
    ]
