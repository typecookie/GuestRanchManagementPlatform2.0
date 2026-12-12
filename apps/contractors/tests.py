from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.contrib.auth.models import User
from django.contrib.auth.models import Permission
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from apps.contractors.models import Contractor, Department


class ContractorTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="adminuser",
            password="password123",
            email="admin@guestranch.com"
        )
        self.client.login(username="adminuser", password="password123")

        self.distributor = Contractor.objects.create(
            name="Rocky Mountain Beverages",
            contact_name="Sarah Connor",
            category=Contractor.Category.DISTRIBUTOR,
            phone="307-555-0199",
            email="orders@rockymountainbev.com",
            address_line_1="100 Mountain View Rd",
            city="Jackson",
            state="WY",
            postal_code="83001"
        )

        self.contractor = Contractor.objects.create(
            name="Apex Electric & HVAC",
            contact_name="Bob Vance",
            category=Contractor.Category.CONTRACTOR,
            phone="307-555-0144",
            email="bob@apexelectric.com",
            address_line_1="450 Industrial Parkway",
            city="Cody",
            state="WY",
            postal_code="82414"
        )

    def test_contractor_model_properties(self):
        self.assertEqual(str(self.distributor), "Rocky Mountain Beverages")
        self.assertIn("100 Mountain View Rd", self.distributor.full_address)
        self.assertIn("Jackson, WY 83001", self.distributor.full_address)

    def test_contractor_list_view(self):
        response = self.client.get(reverse('contractors:contractor_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rocky Mountain Beverages")
        self.assertContains(response, "Apex Electric &amp; HVAC")
        self.assertContains(response, "307-555-0199")

    def test_contractor_list_filter_category(self):
        response = self.client.get(reverse('contractors:contractor_list') + '?category=distributor')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rocky Mountain Beverages")
        self.assertNotContains(response, "Apex Electric &amp; HVAC")

    def test_contractor_detail_view(self):
        response = self.client.get(reverse('contractors:contractor_detail', kwargs={'pk': self.distributor.pk}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Rocky Mountain Beverages")
        self.assertContains(response, "Sarah Connor")
        self.assertContains(response, "307-555-0199")
        self.assertContains(response, "100 Mountain View Rd")

    def test_contractor_create_view(self):
        response = self.client.post(reverse('contractors:contractor_create'), {
            'name': 'High Country Spirits',
            'contact_name': 'Dave Miller',
            'category': 'distributor',
            'phone': '307-555-9988',
            'email': 'dave@highcountry.com',
            'address_line_1': '789 Elk St',
            'city': 'Dubois',
            'state': 'WY',
            'postal_code': '82513',
            'is_active': True,
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Contractor.objects.filter(name='High Country Spirits').exists())

    def test_contractor_edit_view(self):
        response = self.client.post(reverse('contractors:contractor_edit', kwargs={'pk': self.distributor.pk}), {
            'name': 'Rocky Mountain Beverages LLC',
            'contact_name': 'Sarah Connor',
            'category': 'distributor',
            'phone': '307-555-0199',
            'email': 'orders@rockymountainbev.com',
            'address_line_1': '100 Mountain View Rd',
            'city': 'Jackson',
            'state': 'WY',
            'postal_code': '83001',
            'is_active': True,
        })
        self.assertEqual(response.status_code, 302)
        self.distributor.refresh_from_db()
        self.assertEqual(self.distributor.name, 'Rocky Mountain Beverages LLC')

    def test_contractor_delete_view(self):
        pk = self.contractor.pk
        response = self.client.post(reverse('contractors:contractor_delete', kwargs={'pk': pk}))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Contractor.objects.filter(pk=pk).exists())

    def test_quick_add_contractor(self):
        response = self.client.post(reverse('contractors:quick_add_contractor'), {
            'name': 'Grand Teton Brewing',
            'phone': '307-555-3322',
            'category': 'distributor',
            'city': 'Victor',
            'state': 'ID',
        })
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('id', data)
        self.assertEqual(data['name'], 'Grand Teton Brewing')
        self.assertTrue(Contractor.objects.filter(name='Grand Teton Brewing').exists())

    def test_departments_seeded_and_membership_editable(self):
        self.assertEqual(set(Department.objects.values_list('name', flat=True)), {
            'Barn', 'Kitchen', 'Bar', 'Housekeeping', 'Maintenance', 'Office', 'Fishing', 'Kids Program',
        })
        barn = Department.objects.get(code=Department.BARN)
        kitchen = Department.objects.get(name='Kitchen')
        response = self.client.post(reverse('contractors:contractor_edit', args=[self.contractor.pk]), {
            'name': self.contractor.name, 'category': 'contractor', 'is_active': 'on',
            'departments': [barn.pk, kitchen.pk],
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(set(self.contractor.departments.all()), {barn, kitchen})
        self.assertContains(self.client.get(reverse('contractors:contractor_detail', args=[self.contractor.pk])), 'Kitchen')
        self.client.post(reverse('contractors:contractor_edit', args=[self.contractor.pk]), {
            'name': self.contractor.name, 'category': 'contractor', 'is_active': 'on',
            'departments': [kitchen.pk],
        })
        self.assertEqual(list(self.contractor.departments.all()), [kitchen])

    def test_department_management_and_permissions(self):
        url = reverse('contractors:department_list')
        self.assertEqual(self.client.post(url, {'name': 'Gardens'}).status_code, 302)
        self.assertEqual(self.client.post(url, {'name': 'Gardens'}).status_code, 200)
        self.assertContains(self.client.post(url, {}), 'This field is required')
        barn = Department.objects.get(code=Department.BARN)
        self.assertEqual(self.client.post(reverse('contractors:department_edit', args=[barn.pk]), {'name': 'Stables'}).status_code, 302)
        barn.refresh_from_db()
        self.assertEqual(barn.code, Department.BARN)
        user = User.objects.create_user(username='reader', password='password')
        user.user_permissions.add(Permission.objects.get(codename='view_contractor', content_type__app_label='contractors'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {'name': 'Unauthorized'}).status_code, 403)
        self.assertEqual(self.client.post(reverse('contractors:department_edit', args=[barn.pk]), {'name': 'Unauthorized'}).status_code, 403)
        self.assertFalse(Department.objects.filter(name='Unauthorized').exists())
        user.user_permissions.add(Permission.objects.get(codename='change_contractor', content_type__app_label='contractors'))
        self.client.force_login(User.objects.get(pk=user.pk))
        self.assertEqual(self.client.post(url, {'name': 'Gardening'}).status_code, 302)
        self.assertTrue(Department.objects.filter(name='Gardening').exists())


class DepartmentMigrationTests(TransactionTestCase):
    def test_linked_farriers_are_assigned_to_barn(self):
        executor = MigrationExecutor(connection)
        executor.migrate([('contractors', '0001_initial')])
        old_apps = executor.loader.project_state([('horses', '0010_farrierrecord')]).apps
        ContractorOld = old_apps.get_model('contractors', 'Contractor')
        Horse = old_apps.get_model('horses', 'Horse')
        FarrierRecord = old_apps.get_model('horses', 'FarrierRecord')
        linked = ContractorOld.objects.create(name='Farrier')
        unlinked = ContractorOld.objects.create(name='Other')
        horse = Horse.objects.create(name='Horse')
        FarrierRecord.objects.create(horse=horse, contractor_farrier=linked, date='2026-01-01', classification='trim')
        try:
            executor = MigrationExecutor(connection)
            executor.migrate([('contractors', '0002_departments')])
            new_apps = executor.loader.project_state([('contractors', '0002_departments')]).apps
            ContractorNew = new_apps.get_model('contractors', 'Contractor')
            self.assertTrue(ContractorNew.objects.filter(pk=linked.pk, departments__code='barn').exists())
            self.assertFalse(ContractorNew.objects.get(pk=unlinked.pk).departments.exists())
        finally:
            MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
