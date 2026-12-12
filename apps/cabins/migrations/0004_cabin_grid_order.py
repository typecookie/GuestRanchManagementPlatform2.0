from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cabins", "0003_alter_cabin_options_alter_cabin_sort_order_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="cabin",
            name="grid_order",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]