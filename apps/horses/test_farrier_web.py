from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from apps.contractors.models import Contractor, Department
from apps.employees.models import Employee
from apps.horses.models import FarrierRecord, Horse


class FarrierWebTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='admin', password='password')
        self.client.force_login(self.user)
        self.horse = Horse.objects.create(name='Star')
        self.employee = Employee.objects.create(first_name='Jane', last_name='Smith')
        self.contractor = Contractor.objects.create(name='Hoof Service')
        self.barn = Department.objects.get(name='Barn')
        self.contractor.departments.add(self.barn)
        self.url = reverse('horses:farrier_record_create', args=[self.horse.pk])

    def test_only_barn_contractors_can_be_selected(self):
        kitchen = Department.objects.get(name='Kitchen')
        other = Contractor.objects.create(name='Kitchen Service')
        other.departments.add(kitchen)
        page = self.client.get(self.url)
        self.assertContains(page, 'Hoof Service')
        self.assertNotContains(page, 'Kitchen Service')
        response = self.client.post(self.url, {'date': '2025-03-01', 'classification': 'trim',
                                               'contractor_farrier': other.pk})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(FarrierRecord.objects.exists())

    def test_existing_farrier_remains_available_when_department_changes(self):
        record = FarrierRecord.objects.create(horse=self.horse, date='2025-03-01',
                                              classification='trim', contractor_farrier=self.contractor)
        self.contractor.departments.clear()
        url = reverse('horses:farrier_record_update', args=[record.pk])
        self.assertContains(self.client.get(url), 'Hoof Service')
        response = self.client.post(url, {'date': '2025-03-01', 'classification': 'trim',
                                          'contractor_farrier': self.contractor.pk})
        self.assertEqual(response.status_code, 302)

    def test_create_edit_and_delete_with_full_details(self):
        data = {'date': '2025-03-01', 'classification': 'corrective',
                'employee_farrier': self.employee.pk, 'shoe_size': '00', 'drugs': 'Sedative',
                'notes': 'Visit notes', 'corrective_notes': 'Support',
                'left_front_regular': 'on', 'left_front_corrective': 'on',
                'right_hind_corrective': 'on'}
        response = self.client.post(self.url, data)
        self.assertRedirects(response, reverse('horses:horse_detail', args=[self.horse.pk]))
        record = FarrierRecord.objects.get()
        self.assertEqual(record.employee_farrier, self.employee)
        self.assertTrue(record.left_front_regular and record.left_front_corrective and record.right_hind_corrective)
        page = self.client.get(reverse('horses:horse_detail', args=[self.horse.pk]))
        for value in ('Sedative', 'Visit notes', 'Support', 'Front left (corrective)', 'Hind right (corrective)'):
            self.assertContains(page, value)
        data.update({'employee_farrier': '', 'contractor_farrier': self.contractor.pk, 'classification': 'reset'})
        response = self.client.post(reverse('horses:farrier_record_update', args=[record.pk]), data)
        self.assertEqual(response.status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.contractor_farrier, self.contractor)
        self.assertIsNone(record.employee_farrier)
        delete_url = reverse('horses:farrier_record_delete', args=[record.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.assertEqual(FarrierRecord.objects.count(), 1)
        self.assertEqual(self.client.post(delete_url).status_code, 302)
        self.assertFalse(FarrierRecord.objects.exists())

    def test_invalid_farriers_and_missing_date_are_not_saved(self):
        data = {'date': '2025-03-01', 'classification': 'trim'}
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        data.update(employee_farrier=self.employee.pk, contractor_farrier=self.contractor.pk)
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        data.update(contractor_farrier='', date='')
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        self.assertFalse(FarrierRecord.objects.exists())

    def test_read_only_user_cannot_create_edit_or_delete(self):
        record = FarrierRecord.objects.create(horse=self.horse, date='2025-03-01', classification='trim', employee_farrier=self.employee)
        reader = get_user_model().objects.create_user(username='reader', password='password')
        reader.user_permissions.add(*Permission.objects.filter(content_type__app_label='horses', codename__in=['view_horse', 'view_pasture']))
        self.client.force_login(reader)
        self.assertEqual(self.client.get(reverse('horses:horse_detail', args=[self.horse.pk])).status_code, 200)
        for url in (self.url, reverse('horses:farrier_record_update', args=[record.pk]), reverse('horses:farrier_record_delete', args=[record.pk])):
            self.assertNotEqual(self.client.post(url, {}).status_code, 200)
        self.assertTrue(FarrierRecord.objects.filter(pk=record.pk).exists())

    def test_linked_horse_and_contractor_cannot_be_deleted(self):
        FarrierRecord.objects.create(horse=self.horse, date='2025-03-01', classification='trim', contractor_farrier=self.contractor)
        for url in (reverse('horses:horse_delete', args=[self.horse.pk]),
                    reverse('contractors:contractor_delete', args=[self.contractor.pk])):
            response = self.client.post(url, follow=True)
            self.assertContains(response, 'farrier records are linked')
        self.assertTrue(Horse.objects.filter(pk=self.horse.pk).exists())
        self.assertTrue(Contractor.objects.filter(pk=self.contractor.pk).exists())