from django.contrib.auth.models import User, Permission
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.core.management import call_command, CommandError
from io import StringIO
import tempfile
import sqlite3
import zipfile
import gzip
from pathlib import Path
from unittest.mock import patch


class DatabaseBackupWebTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username="backup_admin", password="password123")
        self.user = User.objects.create_user(username="backup_user", password="password123", is_staff=True)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.settings_override = override_settings(BASE_DIR=Path(self.temp_dir.name))
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.url = reverse("core:database_backups")

    def test_only_superusers_can_access_or_create_backups(self):
        with patch("apps.core.views.call_command") as command:
            self.assertEqual(self.client.post(self.url).status_code, 302)
            self.client.force_login(self.user)
            self.assertEqual(self.client.get(self.url).status_code, 302)
            self.assertEqual(self.client.post(self.url).status_code, 302)
            command.assert_not_called()

    def test_page_and_backup_creation(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.url), "Restore a backup")
        with patch("apps.core.views.call_command") as command:
            response = self.client.post(self.url, follow=True)
        self.assertContains(response, "Backup created:")
        self.assertEqual(command.call_args.args, ("backup_db",))
        self.assertTrue(command.call_args.kwargs["include_media"])
        self.assertEqual(Path(command.call_args.kwargs["output"]).parent, Path(self.temp_dir.name) / "backups")

    def test_failure_is_reported(self):
        self.client.force_login(self.admin)
        with patch("apps.core.views.call_command", side_effect=OSError("failed")):
            with self.assertLogs("apps.core.views", level="ERROR"):
                response = self.client.post(self.url, follow=True)
        self.assertContains(response, "Backup failed")


class NavigationSystemTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="nav_admin",
            email="nav_admin@ranch.local",
            password="password123",
        )
        self.client = Client()
        self.client.force_login(self.user)

    def test_dashboard_navigation_renders(self):
        response = self.client.get(reverse("core:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "dashboard")
        self.assertContains(response, "DEPARTMENTS")
        self.assertContains(response, "Office")
        self.assertContains(response, "Barn")
        self.assertContains(response, "Bar")
        self.assertContains(response, "Housekeeping")
        self.assertContains(response, "Maintenance")
        self.assertContains(response, "Admin")

    def test_office_department_navigation(self):
        response = self.client.get(reverse("ranch:office_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "office")
        self.assertContains(response, "Clients")
        self.assertContains(response, "Reservations")
        self.assertContains(response, "Cabins")
        self.assertContains(response, "Distributors & Contractors")
        self.assertContains(response, "Ranch Operations")

    def test_barn_department_navigation(self):
        response = self.client.get(reverse("horses:horse_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "barn")
        self.assertContains(response, "Horses")
        self.assertContains(response, "Pasture Board")
        self.assertContains(response, "Saddles")
        self.assertContains(response, "Distributors & Contractors")
        self.assertContains(response, "Ranch Operations")

    def test_bar_department_navigation(self):
        response = self.client.get(reverse("bar:inventory_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "bar")
        self.assertContains(response, "Bar Inventory")
        self.assertContains(response, "Distributors & Contractors")
        self.assertContains(response, "Ranch Operations")

    def test_housekeeping_department_navigation_excludes_contractors_and_operations(self):
        response = self.client.get(f"{reverse('cabins:cabin_list')}?dept=housekeeping")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "housekeeping")
        self.assertEqual(response.context["active_department_label"], "Housekeeping")
        self.assertContains(response, "Cabins")
        # Housekeeping must NOT have Distributors & Contractors or Ranch Operations
        subnav_html = response.content.decode("utf-8")
        # Isolate department-links container
        links_start = subnav_html.find('<div class="department-links">')
        links_end = subnav_html.find('</div>', links_start)
        dept_links_section = subnav_html[links_start:links_end]
        self.assertNotIn("Distributors & Contractors", dept_links_section)
        self.assertNotIn("Distributors &amp; Contractors", dept_links_section)
        self.assertNotIn("Ranch Operations", dept_links_section)

    def test_maintenance_department_navigation(self):
        response = self.client.get(f"{reverse('vehicles:vehicle_list')}?dept=maintenance")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "maintenance")
        self.assertContains(response, "Vehicles")
        self.assertContains(response, "Cabins")
        self.assertContains(response, "Projects")
        self.assertContains(response, "Distributors & Contractors")
        self.assertContains(response, "Ranch Operations")

    def test_admin_department_navigation(self):
        response = self.client.get(f"{reverse('reservations:operating_dates_list')}?dept=admin")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_department"], "admin")
        self.assertContains(response, "Operating Dates")
        self.assertContains(response, "Employees")
        self.assertContains(response, "User Management")
        self.assertContains(response, "Group Management")
        self.assertContains(response, "Admin")
        self.assertContains(response, "Distributors & Contractors")
        self.assertContains(response, "Ranch Operations")


class DashboardRoutingAndOwnerPhotoSearchTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            username="ranch_admin",
            email="admin@ranch.local",
            password="password123",
        )
        self.owner_user = User.objects.create_user(
            username="ranch_owner_mom",
            email="mom@ranch.local",
            password="password123",
            first_name="Mom",
            last_name="Owner",
        )
        self.owner_user.profile.dashboard = "owner"
        self.owner_user.profile.save()

        self.client = Client()

    def test_default_user_routes_to_operations_dashboard(self):
        self.client.force_login(self.admin_user)
        response = self.client.get(reverse("core:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Management Areas")
        self.assertContains(response, "Today at the Ranch")

    def test_owner_user_routes_to_owner_visual_dashboard(self):
        self.client.force_login(self.owner_user)
        response = self.client.get(reverse("core:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Visual Guest & Group Directory")
        self.assertContains(response, "Search Photos")

    def test_view_parameter_overrides_dashboard(self):
        # Admin user with view=owner
        self.client.force_login(self.admin_user)
        res_owner = self.client.get(f"{reverse('core:dashboard')}?view=owner")
        self.assertEqual(res_owner.status_code, 200)
        self.assertContains(res_owner, "Visual Guest & Group Directory")

        # Owner user with view=default
        self.client.force_login(self.owner_user)
        res_default = self.client.get(f"{reverse('core:dashboard')}?view=default")
        self.assertEqual(res_default.status_code, 200)
        self.assertContains(res_default, "Management Areas")

    def test_owner_photo_search_hierarchy_with_miller_group(self):
        from apps.clients.models import Client as RanchClient, Household, HouseholdMember, TravelGroup, TravelGroupMember

        self.client.force_login(self.owner_user)

        # 1. Travel group with 2 families: Miller Family and Davis Family
        tg = TravelGroup.objects.create(name="Miller & Friends Reunion", group_type="family_reunion")

        hh_miller = Household.objects.create(name="Miller Family")
        hh_davis = Household.objects.create(name="Davis Family")

        TravelGroupMember.objects.create(travel_group=tg, household=hh_miller)
        TravelGroupMember.objects.create(travel_group=tg, household=hh_davis)

        c_dad = RanchClient.objects.create(first_name="John", last_name="Miller", age=45)
        c_mom = RanchClient.objects.create(first_name="Jane", last_name="Miller", age=43)
        c_friend = RanchClient.objects.create(first_name="Sam", last_name="Davis", age=44)

        HouseholdMember.objects.create(household=hh_miller, client=c_dad, relationship="primary", is_primary_contact=True)
        HouseholdMember.objects.create(household=hh_miller, client=c_mom, relationship="spouse")
        HouseholdMember.objects.create(household=hh_davis, client=c_friend, relationship="primary", is_primary_contact=True)

        # 2. Standalone Miller household
        hh_standalone = Household.objects.create(name="Miller Grandparents")
        c_grandpa = RanchClient.objects.create(first_name="Robert", last_name="Miller", age=72)
        HouseholdMember.objects.create(household=hh_standalone, client=c_grandpa, relationship="primary")

        # 3. Standalone Miller client (individual traveler)
        c_solo = RanchClient.objects.create(first_name="Gregory", last_name="Miller", client_type="individual", age=28)

        # Search for "Miller"
        response = self.client.get(f"{reverse('core:dashboard')}?q=Miller")
        self.assertEqual(response.status_code, 200)
        
        # Verify Travel Group and both associated families + members are rendered
        self.assertContains(response, "Miller &amp; Friends Reunion")
        self.assertContains(response, "Miller Family")
        self.assertContains(response, "Davis Family")
        self.assertContains(response, "John Miller")
        self.assertContains(response, "Jane Miller")
        self.assertContains(response, "Sam Davis")

        # Verify Standalone Household and Standalone Client are rendered
        self.assertContains(response, "Miller Grandparents")
        self.assertContains(response, "Robert Miller")
        self.assertContains(response, "Gregory Miller")

        # Verify lightbox elements are present
        self.assertContains(response, "photoLightboxModal")

    def test_owner_dashboard_direct_members_use_travel_group_primary_contact(self):
        from apps.clients.models import Client as RanchClient, TravelGroup, TravelGroupMember

        self.client.force_login(self.owner_user)

        primary_contact = RanchClient.objects.create(first_name="Casey", last_name="Contact")
        organizer = RanchClient.objects.create(first_name="Alex", last_name="Organizer")
        no_contact_member = RanchClient.objects.create(first_name="Jordan", last_name="NoContact")

        group_with_contact = TravelGroup.objects.create(
            name="Contact Group", primary_contact=primary_contact
        )
        TravelGroupMember.objects.create(
            travel_group=group_with_contact, client=primary_contact
        )
        TravelGroupMember.objects.create(
            travel_group=group_with_contact,
            client=organizer,
            role=TravelGroupMember.Role.PRIMARY_ORGANIZER,
        )

        group_without_contact = TravelGroup.objects.create(name="No Contact Group")
        TravelGroupMember.objects.create(
            travel_group=group_without_contact, client=no_contact_member
        )

        preview_response = self.client.get(reverse("core:dashboard"))
        self.assertEqual(preview_response.status_code, 200)
        preview_groups = {
            result["name"]: result for result in preview_response.context["recent_groups"]
        }
        contact_members = {
            member["full_name"]: member
            for member in preview_groups["Contact Group"]["direct_members"]
        }
        self.assertTrue(contact_members[primary_contact.full_name]["is_primary"])
        self.assertFalse(contact_members[organizer.full_name]["is_primary"])
        self.assertEqual(contact_members[organizer.full_name]["relationship"], "Primary Organizer")
        self.assertFalse(
            preview_groups["No Contact Group"]["direct_members"][0]["is_primary"]
        )

        for last_name, group_name, expected_primary in (
            ("Contact", "Contact Group", True),
            ("Organizer", "Contact Group", False),
            ("NoContact", "No Contact Group", False),
        ):
            with self.subTest(last_name=last_name):
                response = self.client.get(f"{reverse('core:dashboard')}?q={last_name}")
                self.assertEqual(response.status_code, 200)
                result = next(
                    result
                    for result in response.context["results"]
                    if result["name"] == group_name
                )
                member = next(
                    member
                    for member in result["direct_members"]
                    if member["full_name"].endswith(last_name)
                )
                self.assertEqual(member["is_primary"], expected_primary)


class DatabaseBackupAndRestoreTests(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.backup_dir = Path(self.temp_dir.name) / "backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir = Path(self.temp_dir.name) / "media"
        self.media_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_backup_db_default_sqlite(self):
        out = StringIO()
        call_command("backup_db", dest_dir=str(self.backup_dir), stdout=out)
        output = out.getvalue()
        self.assertIn("Database backup completed successfully!", output)

        backup_files = list(self.backup_dir.glob("*.sqlite3"))
        self.assertEqual(len(backup_files), 1)

        # Verify integrity of the backup file
        conn = sqlite3.connect(str(backup_files[0]))
        cursor = conn.cursor()
        cursor.execute("PRAGMA integrity_check;")
        res = cursor.fetchone()
        conn.close()
        self.assertEqual(res[0], "ok")

    def test_backup_db_compressed_gzip(self):
        out = StringIO()
        call_command("backup_db", dest_dir=str(self.backup_dir), compress=True, stdout=out)
        output = out.getvalue()
        self.assertIn("Database backup completed successfully!", output)

        backup_files = list(self.backup_dir.glob("*.sqlite3.gz"))
        self.assertEqual(len(backup_files), 1)

        # Verify gzip file content is valid sqlite
        decompressed_data = gzip.decompress(backup_files[0].read_bytes())
        self.assertTrue(decompressed_data.startswith(b"SQLite format 3"))

    def test_backup_db_json_format(self):
        out = StringIO()
        call_command("backup_db", dest_dir=str(self.backup_dir), format="json", stdout=out)
        output = out.getvalue()
        self.assertIn("Database backup completed successfully!", output)

        backup_files = list(self.backup_dir.glob("*.json"))
        self.assertEqual(len(backup_files), 1)
        self.assertGreater(backup_files[0].stat().st_size, 0)

    def test_backup_db_with_media(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            sample_file = self.media_dir / "sample.txt"
            sample_file.write_text("Test media content")

            out = StringIO()
            call_command("backup_db", dest_dir=str(self.backup_dir), include_media=True, stdout=out)
            output = out.getvalue()
            self.assertIn("Database backup completed successfully!", output)

            backup_files = list(self.backup_dir.glob("*.zip"))
            self.assertEqual(len(backup_files), 1)

            with zipfile.ZipFile(backup_files[0], "r") as z:
                names = z.namelist()
                self.assertIn("db.sqlite3", names)
                self.assertTrue(any("sample.txt" in name for name in names))

    def test_restore_db_list(self):
        # Create a backup first
        call_command("backup_db", dest_dir=str(self.backup_dir), stdout=StringIO())

        out = StringIO()
        call_command("restore_db", dir=str(self.backup_dir), list=True, stdout=out)
        output = out.getvalue()
        self.assertIn("Available backups in", output)
        self.assertIn("db_backup_", output)

    def test_restore_db_from_file_and_latest(self):
        User.objects.create_user(username="initial_user", password="password123")

        # Create backup
        out_backup = StringIO()
        call_command("backup_db", dest_dir=str(self.backup_dir), stdout=out_backup)
        backup_files = list(self.backup_dir.glob("*.sqlite3"))
        self.assertEqual(len(backup_files), 1)
        backup_path = backup_files[0]

        # Modify database state
        User.objects.create_user(username="second_user", password="password123")
        self.assertEqual(User.objects.filter(username="second_user").count(), 1)

        # Restore from backup
        out_restore = StringIO()
        call_command("restore_db", file=str(backup_path), no_input=True, stdout=out_restore)
        output = out_restore.getvalue()
        self.assertIn("Database restore completed successfully!", output)

        # Verify second_user is gone and initial_user remains
        self.assertEqual(User.objects.filter(username="initial_user").count(), 1)
        self.assertEqual(User.objects.filter(username="second_user").count(), 0)

        # Verify safety backup was created
        safety_backups = list(self.backup_dir.glob("pre_restore_safety_backup_*.sqlite3"))
        self.assertEqual(len(safety_backups), 1)

    def test_restore_db_invalid_file(self):
        with self.assertRaises(CommandError):
            call_command("restore_db", file="non_existent_file.sqlite3", no_input=True)
