from datetime import datetime, timezone
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.urls import reverse

from .models import Selection, SelectionDirection


class SelectionAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.talents = SelectionDirection.objects.create(code="talents", name="Поддержи таланты")
        cls.staff = get_user_model().objects.create_user("season-admin", is_staff=True)
        cls.staff.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="scholar_form",
            content_type__model__in=("selection", "selectiondirection"),
        ))

    def setUp(self):
        self.client.force_login(self.staff)
        self.add_url = reverse("admin:scholar_form_selection_add")
        self.list_url = reverse("admin:scholar_form_selection_changelist")
        self.window = {
            "direction": self.talents.pk,
            "academic_year": "2030/2031",
            "state": Selection.State.PUBLISHED,
            "opens_at_0": "2030-09-01",
            "opens_at_1": "10:00",
            "closes_at_0": "2030-10-01",
            "closes_at_1": "11:00",
        }

    def test_staff_creates_and_edits_season_with_moscow_times(self):
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        season = Selection.objects.get()
        self.assertEqual(season.opens_at, datetime(2030, 9, 1, 7, tzinfo=timezone.utc))
        self.assertEqual(season.closes_at, datetime(2030, 10, 1, 8, tzinfo=timezone.utc))
        response = self.client.get(self.list_url)
        for value in ("2030/2031", "Опубликован", "10:00", "11:00"):
            self.assertContains(response, value)

        change_url = reverse("admin:scholar_form_selection_change", args=[season.pk])
        self.assertRedirects(
            self.client.post(change_url, {**self.window, "closes_at_0": "2030-10-02"}),
            self.list_url,
        )
        season.refresh_from_db()
        self.assertEqual(season.closes_at, datetime(2030, 10, 2, 8, tzinfo=timezone.utc))

    def test_invalid_window_displays_form_error(self):
        response = self.client.post(
            self.add_url, {**self.window, "closes_at_0": "2030-09-01", "closes_at_1": "10:00"}
        )
        self.assertContains(response, "Окончание приёма должно быть позже начала.")
        self.assertFalse(Selection.objects.exists())

    def test_overlapping_draft_can_be_published_only_after_conflict_is_archived(self):
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        first = Selection.objects.get()
        second_window = {**self.window, "academic_year": "2031/2032"}
        draft_window = {**second_window, "state": Selection.State.DRAFT}
        self.assertRedirects(self.client.post(self.add_url, draft_window), self.list_url)

        second = Selection.objects.get(academic_year="2031/2032")
        change_url = reverse("admin:scholar_form_selection_change", args=[second.pk])
        response = self.client.post(change_url, second_window)
        self.assertContains(response, "Окно приёма пересекается с окном другого опубликованного отбора этого направления.")
        second.refresh_from_db()
        self.assertEqual(second.state, Selection.State.DRAFT)

        first_change_url = reverse("admin:scholar_form_selection_change", args=[first.pk])
        archived_window = {**self.window, "state": Selection.State.ARCHIVED}
        self.assertRedirects(self.client.post(first_change_url, archived_window), self.list_url)
        self.assertRedirects(self.client.post(change_url, second_window), self.list_url)

    def test_published_windows_can_touch_at_one_endpoint(self):
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        next_window = {
            **self.window,
            "academic_year": "2031/2032",
            "opens_at_0": "2030-10-01",
            "opens_at_1": "11:00",
            "closes_at_0": "2030-11-01",
        }
        self.assertRedirects(self.client.post(self.add_url, next_window), self.list_url)

    def test_published_windows_can_overlap_across_directions(self):
        nto = SelectionDirection.objects.create(code="nto", name="НТО")
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        self.assertRedirects(
            self.client.post(self.add_url, {**self.window, "direction": nto.pk}), self.list_url
        )

    def test_staff_creates_direction_and_cannot_delete_it_after_use(self):
        direction_add_url = reverse("admin:scholar_form_selectiondirection_add")
        direction_list_url = reverse("admin:scholar_form_selectiondirection_changelist")
        data = {"code": "nto", "name": "НТО"}
        self.assertRedirects(self.client.post(direction_add_url, data), direction_list_url)
        direction = SelectionDirection.objects.get(code="nto")
        self.assertContains(self.client.get(self.add_url), "НТО")
        self.assertEqual(self.client.post(direction_add_url, data).status_code, 200)
        self.assertEqual(SelectionDirection.objects.filter(code="nto").count(), 1)

        self.assertRedirects(
            self.client.post(self.add_url, {**self.window, "direction": direction.pk}), self.list_url
        )
        delete_url = reverse("admin:scholar_form_selectiondirection_delete", args=[direction.pk])
        self.assertEqual(self.client.post(delete_url, {"post": "yes"}).status_code, 200)
        self.assertTrue(SelectionDirection.objects.filter(pk=direction.pk).exists())
        self.assertTrue(Selection.objects.filter(direction=direction).exists())

    def test_delete_is_disabled_and_staff_without_permissions_cannot_manage_seasons(self):
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        season = Selection.objects.get()
        delete_url = reverse("admin:scholar_form_selection_delete", args=[season.pk])
        self.assertEqual(self.client.post(delete_url, {"post": "yes"}).status_code, 403)
        self.assertTrue(Selection.objects.filter(pk=season.pk).exists())

        unprivileged = get_user_model().objects.create_user("unprivileged-staff", is_staff=True)
        self.client.force_login(unprivileged)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.post(self.add_url, self.window).status_code, 403)

    @skipUnless(connection.vendor == "postgresql", "The exclusion constraint runs on PostgreSQL.")
    def test_database_rejects_overlaps_without_form_validation(self):
        self.assertRedirects(self.client.post(self.add_url, self.window), self.list_url)
        first = Selection.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Selection.objects.create(
                direction=first.direction,
                academic_year="2031/2032",
                state=Selection.State.PUBLISHED,
                opens_at=first.opens_at,
                closes_at=first.closes_at,
            )
