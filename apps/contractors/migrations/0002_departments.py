from django.db import migrations, models


def seed_departments(apps, schema_editor):
    Department = apps.get_model('contractors', 'Department')
    FarrierRecord = apps.get_model('horses', 'FarrierRecord')
    Contractor = apps.get_model('contractors', 'Contractor')
    db = schema_editor.connection.alias
    names = [
        ('barn', 'Barn'), ('kitchen', 'Kitchen'), ('bar', 'Bar'),
        ('housekeeping', 'Housekeeping'), ('maintenance', 'Maintenance'),
        ('office', 'Office'), ('fishing', 'Fishing'), ('kids-program', 'Kids Program'),
    ]
    for code, name in names:
        Department.objects.using(db).get_or_create(code=code, defaults={'name': name})
    barn = Department.objects.using(db).get(code='barn')
    contractor_ids = FarrierRecord.objects.using(db).exclude(
        contractor_farrier_id__isnull=True
    ).values_list('contractor_farrier_id', flat=True).distinct()
    through = Contractor.departments.through
    through.objects.using(db).bulk_create(
        [through(contractor_id=pk, department_id=barn.pk) for pk in contractor_ids],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ('contractors', '0001_initial'),
        ('horses', '0010_farrierrecord'),
    ]

    operations = [
        migrations.CreateModel(
            name='Department',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100, unique=True)),
                ('code', models.SlugField(blank=True, editable=False, max_length=100, null=True, unique=True)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.AddField(
            model_name='contractor',
            name='departments',
            field=models.ManyToManyField(blank=True, related_name='contractors', to='contractors.department'),
        ),
        migrations.RunPython(seed_departments, migrations.RunPython.noop),
    ]