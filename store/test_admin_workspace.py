from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import Book


class AdminWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username="workspace-audit")
        cls.book = Book.objects.create(title="کتاب آزمایشی", slug="workspace-audit", price=10000)

    def test_workspace_assets_are_shared_across_admin_views(self):
        self.client.force_login(self.admin)
        routes = (
            reverse("admin:index"),
            reverse("admin:store_book_changelist"),
            reverse("admin:store_book_change", args=[self.book.pk]),
            reverse("admin:store-maintenance"),
        )
        for route in routes:
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "admin/workspace.css")
                self.assertContains(response, "admin/workspace.js")
                self.assertContains(response, 'class="kb-workspace-mobile"')
                self.assertContains(response, 'method="post" action="' + reverse("admin:logout") + '"')

    def test_login_does_not_expose_management_navigation(self):
        response = self.client.get(reverse("admin:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "admin/workspace.css")
        self.assertNotContains(response, 'class="kb-workspace-mobile"')
