from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse


ADMIN_DOMAIN = "admin.qa.example.test"
QA_DOMAIN = "qa.example.test"


@override_settings(QA_ADMIN_DOMAIN=ADMIN_DOMAIN, ALLOWED_HOSTS=[ADMIN_DOMAIN, QA_DOMAIN])
class MailpitAuthorizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser("qa-admin")
        cls.staff = users.create_user("qa-staff", is_staff=True)
        cls.candidate = users.create_user("qa-candidate")

    def authorize(self, method="GET", origin=None, host=ADMIN_DOMAIN, secure=True):
        headers = {"HTTP_HOST": host, "HTTP_X_FORWARDED_METHOD": method}
        if origin is not None:
            headers["HTTP_ORIGIN"] = origin
        return self.client.get(reverse("qa_mailpit_auth"), secure=secure, **headers)

    def test_only_active_superuser_can_open_inbox(self):
        self.assertRedirects(
            self.authorize(), "/admin/login/?next=/mailpit/", fetch_redirect_response=False,
        )
        for user in (self.staff, self.candidate):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.authorize().status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.authorize().status_code, 204)
        self.client.logout()
        self.assertEqual(self.authorize().status_code, 302)
        self.client.force_login(self.admin)
        get_user_model().objects.filter(pk=self.admin.pk).update(is_active=False)
        self.assertEqual(self.authorize().status_code, 302)

    def test_authorizes_requests_only_on_qa_admin_https(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.authorize(host=QA_DOMAIN).status_code, 404)
        self.assertEqual(self.authorize(secure=False).status_code, 404)
        with self.settings(QA_ADMIN_DOMAIN=""):
            self.assertEqual(self.authorize().status_code, 404)

    def test_rejects_cross_origin_and_unattributed_writes(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.authorize("DELETE").status_code, 403)
        self.assertEqual(self.authorize("POST", f"https://{QA_DOMAIN}").status_code, 403)
        self.assertEqual(self.authorize("GET", f"https://{QA_DOMAIN}").status_code, 403)
        self.assertEqual(self.authorize("POST", f"https://{ADMIN_DOMAIN}").status_code, 204)
        self.assertEqual(self.authorize("GET", f"https://{ADMIN_DOMAIN}").status_code, 204)
