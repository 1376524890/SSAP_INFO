"""Startup invariants checked against the repository's actual Dify configuration."""
from datetime import datetime
import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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



    def test_split_waitable_separates_disabled_healthcheck_services(self):
        topology = {
            "services": {
                "api": {"healthcheck": {"test": ["CMD", "curl", "-f", "http://localhost:5001/health"]}},
                "agent_backend": {},
                "nginx": {"healthcheck": None},
                "worker": {"healthcheck": {"test": ["CMD-SHELL", "celery ping"], "disable": True}},
                "worker_beat": {"healthcheck": {"test": ["CMD-SHELL", "celery ping"], "disable": True}},
            }
        }
        checked, disabled = start_services.split_waitable(
            topology, ["agent_backend", "api", "worker", "worker_beat", "nginx"],
        )
        self.assertEqual(checked, ["agent_backend", "api", "nginx"])
        self.assertEqual(disabled, ["worker", "worker_beat"])

    def test_prepare_runtime_never_waits_on_disabled_healthchecks_and_checks_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            compose_file = directory / "docker-compose.yaml"
            env_file = directory / ".env"
            compose_file.write_text("services: {}\n", encoding="utf-8")
            env_file.write_text("", encoding="utf-8")
            revision = start_services.fingerprint()
            topology = {
                "name": "ssap_qa_dify",
                "networks": {"default": {"name": "ssap_qa_dify_default"}},
                "services": {
                    "api": {"build": {"context": str(start_services.RUNTIME)},
                            "healthcheck": {"test": ["CMD", "curl", "-f", "http://localhost:5001/health"]}},
                    "worker": {"build": {"context": str(start_services.RUNTIME)},
                               "healthcheck": {"test": ["CMD-SHELL", "celery ping"], "disable": True}},
                    "agent_backend": {"build": {"context": str(start_services.RUNTIME)}},
                    "worker_beat": {"healthcheck": {"test": ["CMD-SHELL", "celery ping"], "disable": True}},
                    "nginx": {},
                },
            }

            calls = []
            rebuilt = {"done": False}
            worker_beat_status = {"value": "running"}

            def fake_command(argv, *, directory=None, env=None, capture=True, timeout=90):
                calls.append(argv)
                if "config" in argv and "--services" in argv:
                    return "\n".join(topology["services"]) + "\n"
                if "config" in argv and "--format" in argv:
                    return json.dumps(topology)
                if "ps" in argv:
                    service = argv[-1]
                    return f"cid-{service}\n"
                if "inspect" in argv:
                    cid = argv[2]
                    fmt = argv[4]
                    if "State.Status" in fmt:
                        return (worker_beat_status["value"] if cid == "cid-worker_beat" else "running") + "\n"
                    return (revision if rebuilt["done"] else "") + "\n"
                if "up" in argv and "--no-deps" in argv and "api" in argv:
                    rebuilt["done"] = True
                return ""

            notes = []
            config = {
                "network": {"name": "ssap_qa_dify_default"},
                "runtime": {"directory": str(directory), "project": "ssap_qa_dify", "files": ["docker-compose.yaml"]},
            }
            with mock.patch.object(start_services, "command", side_effect=fake_command):
                start_services.prepare_runtime("docker", config, lambda k, m: notes.append((k, m)))

            up_calls = [argv for argv in calls if "up" in argv]
            self.assertEqual(len(up_calls), 4)
            for argv in up_calls:
                if "--wait" in argv:
                    self.assertNotIn("worker", argv)
                    self.assertNotIn("worker_beat", argv)
            self.assertTrue(any("worker" in argv and "--wait" not in argv for argv in up_calls))
            self.assertTrue(any("worker_beat" in argv and "--wait" not in argv for argv in up_calls))

            # If a disabled-healthcheck container is not running, prepare_runtime must fail clearly.
            worker_beat_status["value"] = "exited"
            with mock.patch.object(start_services, "command", side_effect=fake_command):
                with self.assertRaisesRegex(start_services.StartupError, "worker_beat"):
                    start_services.prepare_runtime("docker", config, lambda k, m: None)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class StartupDatabaseTests(unittest.TestCase):
    def test_readonly_board_status(self):
        import campus.start_checks as campus_start_checks
        from identity import connect
        with connect() as db:
            db.execute("SET TRANSACTION READ ONLY")
            self.assertIsNone(campus_start_checks.retrieval_target(db, []))
            result = campus_start_checks.observations(db)
            self.assertEqual(set(result), {"today", "week"})
            for message in result.values():
                self.assertTrue(message)
