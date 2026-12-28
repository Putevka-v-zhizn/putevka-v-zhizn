from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse


class AdminMailpitLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser("mailpit-admin")
        cls.staff = users.create_user("mailpit-staff", is_staff=True)

    @override_settings(MAILPIT_INBOX_URL="http://127.0.0.1:8025")
    def test_local_staff_can_open_configured_inbox_from_admin_header(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, 'href="http://127.0.0.1:8025" target="_blank"')
        self.assertContains(response, 'id="logout-form"')

    @override_settings(MAILPIT_INBOX_URL="")
    def test_hidden_without_configured_inbox(self):
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse("admin:index")), "Тестовая почта")

    @override_settings(
        QA_ADMIN_DOMAIN="admin.qa.example.test",
        MAILPIT_INBOX_URL="https://admin.qa.example.test/mailpit/",
    )
    def test_qa_link_is_shown_only_to_superusers(self):
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse("admin:index")), "Тестовая почта")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertContains(response, 'href="https://admin.qa.example.test/mailpit/" target="_blank"')
