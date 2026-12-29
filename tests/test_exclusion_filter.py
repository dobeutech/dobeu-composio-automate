"""Tests for scripts/exclusion_filter.py. Run: python3 -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Final

ROOT: Final[Path] = Path(__file__).resolve().parent.parent
SCRIPT: Final[Path] = ROOT / "scripts" / "exclusion_filter.py"
sys.path.insert(0, str(SCRIPT.parent))

from exclusion_filter import ExclusionZoneError, allowed, load_exclusions  # noqa: E402

SITE_ID: Final[str] = "aaaa1111-bbbb-4ccc-8ddd-eeee22223333"
EXTRA_ID: Final[str] = "11111111-2222-4333-8444-555555555555"
UPPER_ID: Final[str] = "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"
ZONE: Final[str] = json.dumps({
    "github_repos": ["example-org/client-site", "example-org/sample-customer-site", "example-org/sample-customer-shop"],
    "netlify_project_uuids": [EXTRA_ID, SITE_ID],
    "dts_enforcement_issue": "DTS-1653",
    "version": "v5.0",
})


def keep(*items: Any, zone: str = ZONE) -> list[Any]:
    return list(allowed(items, load_exclusions(zone)))


class BlocksCustomerWork(unittest.TestCase):
    def test_every_form_of_a_listed_repo_is_dropped(self) -> None:
        for name in ("sample-customer-site", "sample-customer-shop"):
            for form in (name, name.upper(), f"dobeutech/{name}", f"other-owner/{name}",
                         f"https://github.com/dobeutech/{name}.git", f"git@github.com:dobeutech/{name}.git",
                         f"https://api.github.com/repos/dobeutech/{name}/pulls/1"):
                with self.subTest(form=form):
                    self.assertEqual(keep(form), [])

    def test_listed_netlify_id_is_dropped_in_any_case(self) -> None:
        self.assertEqual(keep(SITE_ID, SITE_ID.upper(), {"site": {"id": SITE_ID}}), [])

    def test_repos_and_ids_from_the_configured_zone_are_dropped(self) -> None:
        self.assertEqual(keep("example-org/client-site", "new-owner/client-site", {"site_id": EXTRA_ID}), [])
        self.assertEqual(keep(UPPER_ID.lower(), zone=json.dumps({"netlify": [UPPER_ID]})), [])
        self.assertEqual(keep("example-org/client-site", zone='{"github": ["example-org/client-site.git"]}'), [])

    def test_netlify_deploy_addresses_are_dropped(self) -> None:
        self.assertEqual(keep("https://main--sample-customer-site.netlify.app",
                              {"deploy_ssl_url": "https://64f0c0ffee--sample-customer-site.netlify.app"}), [])

    def test_api_shaped_records_are_dropped(self) -> None:
        self.assertEqual(keep({"full_name": "dobeutech/sample-customer-site"},
                              {"nameWithOwner": "dobeutech/sample-customer-site"},
                              {"name": "client-site", "owner": {"login": "example-org"}}), [])

    def test_encoded_addresses_and_listings_keyed_by_repo_are_dropped(self) -> None:
        self.assertEqual(keep("https://example.com/?repo=dobeutech%2Fsample-customer-site",
                              {"dobeutech/sample-customer-site": {"state": "open"}},
                              [{"repos": [{"example-org/client-site": "open"}]}]), [])

    def test_a_record_with_nothing_to_check_is_dropped(self) -> None:
        self.assertEqual(keep({"id": 42}, {}, None, ""), [])


class KeepsOwnWork(unittest.TestCase):
    def test_other_repos_pass_through_unchanged_and_in_order(self) -> None:
        mine: list[Any] = ["dobeutech/dobeu-composio-automate", {"full_name": "dobeutech/statminer", "id": 7}]
        self.assertEqual(keep(mine[0], "dobeutech/sample-customer-site", mine[1]), mine)

    def test_longer_names_are_not_mistaken_for_the_customer_repo(self) -> None:
        names: tuple[str, ...] = ("my-client-site", "client-site-template", "client-sites")
        self.assertEqual(keep(*names), list(names))

    def test_a_common_word_as_repo_name_does_not_drop_own_repos(self) -> None:
        mine: dict[str, str] = {"full_name": "dobeutech/statminer", "description": "Data website", "website": "none"}
        self.assertEqual(keep(mine, zone='{"github": ["example-org/website"]}'), [mine])

    def test_zone_metadata_is_not_treated_as_an_identifier(self) -> None:
        self.assertEqual(keep("release v5.0 for DTS-1653"), ["release v5.0 for DTS-1653"])


class FiltersBeforeIteration(unittest.TestCase):
    def test_the_loop_body_never_sees_a_customer_repo(self) -> None:
        touched: list[str] = []
        for repo in allowed(iter(["a/one", "dobeutech/sample-customer-site", "a/two"]), load_exclusions(ZONE)):
            touched.append(repo)
        self.assertEqual(touched, ["a/one", "a/two"])


class FailsClosed(unittest.TestCase):
    def test_a_missing_or_broken_zone_stops_the_run(self) -> None:
        for raw in (None, "", "  ", "not json", "[]", "{}", '{"github": "one-string"}', '{"github": [1]}',
                    '{"github": [""]}', '{"github": ["a/b/"]}', '{"netlify": ["not-a-uuid"]}',
                    '{"github": [], "netlify": []}'):
            with self.subTest(raw=raw), self.assertRaises(ExclusionZoneError):
                load_exclusions(raw)

    def test_every_documented_key_spelling_is_read(self) -> None:
        for key in ("github", "github_repos"):
            zone: str = json.dumps({key: ["example-org/client-site"]})
            with self.subTest(key=key):
                self.assertEqual(keep("example-org/client-site", zone=zone), [])
        for key in ("netlify", "netlify_uuids", "netlify_project_uuids"):
            zone = json.dumps({key: [EXTRA_ID]})
            with self.subTest(key=key):
                self.assertEqual(keep(EXTRA_ID, zone=zone), [])

    def test_a_key_that_would_be_ignored_stops_the_run(self) -> None:
        for extra in ('"netlify_ids": ["x"]',
                      '"github_repo": "a/c"', '"clients": {"github": ["a/c"]}', '"github": ["a/c"]'):
            with self.subTest(extra=extra), self.assertRaises(ExclusionZoneError):
                load_exclusions('{"github": ["a/b"], ' + extra + "}")


class CommandLine(unittest.TestCase):
    def run_cli(self, text: str, zone: str | None) -> subprocess.CompletedProcess[str]:
        env: dict[str, str] = {k: v for k, v in os.environ.items() if k != "EXCLUSION_ZONE_JSON"}
        if zone is not None:
            env["EXCLUSION_ZONE_JSON"] = zone
        return subprocess.run([sys.executable, str(SCRIPT)], input=text, env=env, capture_output=True, text=True,
                              timeout=30, check=False)

    def test_filters_a_json_array_without_printing_what_it_dropped(self) -> None:
        done = self.run_cli('[{"name": "statminer"}, {"name": "client-site"}]', ZONE)
        self.assertEqual((done.returncode, json.loads(done.stdout)), (0, [{"name": "statminer"}]))
        self.assertIn("1 excluded", done.stderr)
        self.assertNotIn("client-site", done.stderr)

    def test_no_zone_means_no_output_and_a_failing_exit(self) -> None:
        done = self.run_cli('[{"name": "statminer"}]', None)
        self.assertEqual((done.returncode, done.stdout), (2, ""))

    def test_input_that_is_not_a_json_array_is_refused(self) -> None:
        for text in ("", "statminer", '{"name": "statminer"}'):
            with self.subTest(text=text):
                done = self.run_cli(text, ZONE)
                self.assertEqual((done.returncode, done.stdout), (2, ""))


if __name__ == "__main__":
    unittest.main()
