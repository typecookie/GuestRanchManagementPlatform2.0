from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.forms import modelform_factory
from django.test import TestCase

from apps.contractors.models import Contractor
from apps.employees.models import Employee
from apps.horses.models import FarrierRecord, Horse


class FarrierRecordTests(TestCase):
    def setUp(self):
        self.horse = Horse.objects.create(name="Thunder")
        self.employee = Employee.objects.create(first_name="Jane", last_name="Doe")
        self.contractor = Contractor.objects.create(name="Farrier Service")

    def record(self, **kwargs):
        values = {
            'horse': self.horse,
            'date': date(2025, 1, 15),
            'classification': FarrierRecord.Classification.TRIM,
        }
        values.update(kwargs)
        return FarrierRecord(**values)

    def test_both_farrier_types_and_classifications_validate(self):
        for classification, _ in FarrierRecord.Classification.choices:
            for farrier in ({'employee_farrier': self.employee}, {'contractor_farrier': self.contractor}):
                with self.subTest(classification=classification, farrier=farrier):
                    self.record(classification=classification, **farrier).full_clean()

    def test_requires_exactly_one_farrier(self):
        for farriers in ({}, {'employee_farrier': self.employee, 'contractor_farrier': self.contractor}):
            with self.subTest(farriers=farriers), self.assertRaises(ValidationError):
                self.record(**farriers).full_clean()

    def test_model_form_validates_farrier_and_classification(self):
        form_class = modelform_factory(FarrierRecord, fields=['horse', 'date', 'classification', 'employee_farrier', 'contractor_farrier'])
        data = {'horse': self.horse.pk, 'date': '2025-01-15', 'classification': 'trim'}
        self.assertFalse(form_class(data).is_valid())
        self.assertTrue(form_class({**data, 'employee_farrier': self.employee.pk}).is_valid())
        self.assertFalse(form_class({**data, 'employee_farrier': self.employee.pk, 'contractor_farrier': self.contractor.pk}).is_valid())
        self.assertFalse(form_class({**data, 'employee_farrier': self.employee.pk, 'classification': 'invalid'}).is_valid())

    def test_database_enforces_exactly_one_farrier(self):
        for farriers in ({}, {'employee_farrier': self.employee, 'contractor_farrier': self.contractor}):
            with self.subTest(farriers=farriers), self.assertRaises(IntegrityError), transaction.atomic():
                self.record(**farriers).save()

    def test_history_and_quarter_details_are_preserved(self):
        first = self.record(
            employee_farrier=self.employee, notes='Visit notes', shoe_size='00', drugs='Sedative',
            corrective_notes='Support', left_front_regular=True, right_front_corrective=True,
            left_hind_corrective=True, right_hind_regular=True,
        )
        first.full_clean()
        first.save()
        second = self.record(date=date(2025, 2, 15), contractor_farrier=self.contractor)
        second.save()
        self.assertEqual(list(self.horse.farrier_records.all()), [second, first])
        first.refresh_from_db()
        self.assertEqual((first.notes, first.shoe_size, first.drugs, first.corrective_notes),
                         ('Visit notes', '00', 'Sedative', 'Support'))
        for quarter in ('left_front', 'right_front', 'left_hind', 'right_hind'):
            for kind in ('regular', 'corrective'):
                self.assertEqual(getattr(first, f'{quarter}_{kind}'),
                                 (quarter, kind) in {('left_front', 'regular'), ('right_front', 'corrective'),
                                                     ('left_hind', 'corrective'), ('right_hind', 'regular')})
        for obj in (self.horse, self.employee, self.contractor):
            with self.subTest(obj=obj), self.assertRaises(ProtectedError):
                obj.delete()