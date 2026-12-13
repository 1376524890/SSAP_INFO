"""Startup invariants checked against the repository's actual Dify configuration."""
from datetime import datetime
import os
import unittest

import yaml

from scripts import start_services
from scripts.dify_deploy import DeploymentError, MANIFEST, verify_publication


class StartupContracts(unittest.TestCase):
    def test_weekly_schedule_matches_deployed_definition(self):
        source = MANIFEST.parents[1] / "apps/scheduled-insights.app.yaml"
        nodes = yaml.safe_load(source.read_text())["workflow"]["graph"]["nodes"]
        schedule, = [node["data"] for node in nodes if node["data"]["type"] == "trigger-schedule"]
        self.assertEqual(schedule["timezone"], "Asia/Shanghai")
        self.assertEqual(schedule["frequency"], "weekly")
        self.assertEqual(schedule["visual_config"]["weekdays"], ["mon"])
        self.assertEqual(schedule["visual_config"]["time"], "7:00 AM")
        self.assertEqual(start_services.next_weekly(datetime.fromisoformat("2026-12-13T22:59:59+00:00")),
                         datetime.fromisoformat("2026-12-14T07:00:00+08:00"))
        self.assertEqual(start_services.next_weekly(datetime.fromisoformat("2026-12-14T07:00:00+08:00")),
                         datetime.fromisoformat("2026-12-21T07:00:00+08:00"))

    def test_unbound_schedule_is_not_a_valid_publication(self):
        source = MANIFEST.parents[1] / "apps/scheduled-insights.app.yaml"
        workflow = yaml.safe_load(source.read_text())["workflow"]
        with self.assertRaisesRegex(DeploymentError, "Agent"):
            verify_publication("scheduled-insights", workflow, workflow, {})

    def test_runtime_revision_is_passed_to_both_builds(self):
        root = start_services.RUNTIME
        services = yaml.safe_load((root / "compose.yaml").read_text())["services"]
        self.assertEqual(set(services), set(start_services.PATCHED))
        self.assertEqual(services["api"]["image"], services["worker"]["image"])
        self.assertEqual(len(start_services.fingerprint()), 64)
        for service in services.values():
            self.assertIn("SSAP_RUNTIME_REVISION", service["build"]["args"])
        self.assertIn("club.cyberpioneer.ssap.runtime=$SSAP_RUNTIME_REVISION", (root / "Dockerfile").read_text())

    def test_external_deployment_never_requires_local_compose_files(self):
        self.assertIsNone(start_services.local_project("docker", {"runtime": False}))
        self.assertIsNone(start_services.local_project("docker", {}))
        with self.assertRaises(start_services.StartupError):
            start_services.local_project("docker", {"runtime": {"directory": ".", "files": ["compose.yaml"]}})


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class StartupDatabaseTests(unittest.TestCase):
    def test_readonly_board_status(self):
        import campus_start_checks
        from identity import connect
        with connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            self.assertIsNone(campus_start_checks.retrieval_target(db, []))
            result = campus_start_checks.observations(db)
            self.assertEqual(set(result), {"today", "week"})
            for message in result.values():
                self.assertTrue(message)
