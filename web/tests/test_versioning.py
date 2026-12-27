import datetime
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from web.versioning import date_version, release_notes, resolve_version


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

    def test_release_notes_extracts_only_requested_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'RELEASE_NOTES.md'
            path.write_text(
                '# Notes\n\n'
                '## 26.12.27r130\n\n- 当前版本\n\n'
                '## 26.12.27r129\n\n- 历史版本\n',
                encoding='utf-8',
            )
            self.assertEqual(
                release_notes('26.12.27r130', path),
                '- 当前版本',
            )
            self.assertEqual(
                release_notes('26.12.27r129', path),
                '- 历史版本',
            )
            self.assertEqual(
                release_notes('missing', path),
                '',
            )
