import datetime

from django.test import SimpleTestCase

from web.versioning import date_version, resolve_version


class VersioningTests(SimpleTestCase):
    def test_date_version_uses_beijing_date_and_total_commit_count(self):
        self.assertEqual(
            date_version(datetime.date(2026, 12, 27), 129),
            '26.12.27r129',
        )

    def test_new_and_legacy_tags_are_preserved_for_tag_builds(self):
        self.assertEqual(
            resolve_version(
                'tag',
                'v26.12.27r129',
                day=datetime.date(2026, 12, 28),
                count=130,
            ),
            '26.12.27r129',
        )
        self.assertEqual(
            resolve_version(
                'tag',
                'v26.12.26',
                day=datetime.date(2026, 12, 28),
                count=130,
            ),
            '26.12.26',
        )

    def test_branch_builds_compute_current_version(self):
        self.assertEqual(
            resolve_version(
                'branch',
                'main',
                day=datetime.date(2026, 12, 27),
                count=129,
            ),
            '26.12.27r129',
        )

    def test_invalid_tag_falls_back_to_computed_version(self):
        self.assertEqual(
            resolve_version(
                'tag',
                'v-next',
                day=datetime.date(2026, 12, 27),
                count=129,
            ),
            '26.12.27r129',
        )
