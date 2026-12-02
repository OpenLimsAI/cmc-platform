"""Service-control regression checks. No application imports or database access."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("mac_services", Path(__file__).with_name("mac_services.py"))
services = importlib.util.module_from_spec(spec)
spec.loader.exec_module(services)


def config():
    return {"DATABASE_URL": "postgresql+asyncpg://user:p%40ss@127.0.0.1:15432/cmab_mdm",
            "DATABASE_URL_SYNC": "postgresql://user:p%40ss@127.0.0.1:15432/cmab_mdm",
            "REDIS_URL": "redis://127.0.0.1:16379/0"}


class NativeServicesTests(unittest.TestCase):
    def test_url_translation_preserves_credentials_and_options(self):
        self.assertEqual(services.local_url("postgresql://user:p%40ss@postgres:5432/cmab_mdm?sslmode=disable", "postgres", 5432, 15432),
                         "postgresql://user:p%40ss@127.0.0.1:15432/cmab_mdm?sslmode=disable")

    def test_unexpected_source_rejected_without_secret(self):
        with self.assertRaises(ValueError) as raised:
            services.local_url("postgresql://user:private@elsewhere:5432/cmab_mdm", "postgres", 5432, 15432)
        self.assertNotIn("private", str(raised.exception))

    def test_database_target_must_remain_local_business_database(self):
        for target in ("postgresql://user@127.0.0.1:15432/cmab_test", "postgresql://user@remote:5433/cmab_mdm"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                services.validate_config({**config(), "DATABASE_URL_SYNC": target})

    def test_application_cannot_use_test_redis(self):
        with self.assertRaises(ValueError):
            services.validate_config({**config(), "REDIS_URL": "redis://127.0.0.1:16379/15"})

    def test_private_configuration_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps(config()))
            path.chmod(0o644)
            with patch.object(services, "CONFIG", path), self.assertRaises(ValueError):
                services.load_config()
            path.chmod(0o600)
            with patch.object(services, "CONFIG", path):
                self.assertEqual(services.load_config(), config())

    def test_effective_settings_are_preserved_in_child_environment(self):
        with patch.object(services, "load_config", return_value={**config(), "SECRET_KEY": "private", "MDM_OIDC_ENABLED": False}):
            env = services.backend_environment()
        self.assertEqual(env["SECRET_KEY"], "private")
        self.assertEqual(env["MDM_OIDC_ENABLED"], "false")
        self.assertEqual(env["MDM_ENV_FILE"], "")

    def test_frontend_definition_has_fixed_local_port_without_secrets(self):
        with patch.object(services.shutil, "which", return_value="/test/node"):
            definition = services.definition("frontend")
        program = definition["ProgramArguments"]
        self.assertIn("15173", program)
        self.assertIn("127.0.0.1", program)
        self.assertIn("--strictPort", program)
        self.assertNotIn("SECRET_KEY", str(definition))

    def test_backend_definition_does_not_embed_private_configuration(self):
        definition = services.definition("backend")
        self.assertIn("serve-backend", definition["ProgramArguments"])
        self.assertNotIn("DATABASE_URL", str(definition))

    def test_subprocess_error_does_not_print_captured_secrets(self):
        result = SimpleNamespace(returncode=1, stdout="secret", stderr="private")
        with patch.object(services.subprocess, "run", return_value=result), self.assertRaises(RuntimeError) as raised:
            services.command(["docker", "inspect", "backend"])
        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("private", str(raised.exception))

    def test_single_service_stop_does_not_stop_frontend_or_docker(self):
        with patch.object(services, "check_owner"), patch.object(services, "loaded", side_effect=[SimpleNamespace(returncode=0), SimpleNamespace(returncode=1)]), patch.object(services.socket, "socket") as sock, patch.object(services, "command") as command:
            sock.return_value.__enter__.return_value.connect_ex.return_value = 1
            services.stop(["backend"])
        self.assertEqual(command.call_count, 1)
        self.assertEqual(command.call_args.args[0][1], "bootout")
        self.assertTrue(command.call_args.args[0][2].endswith(".backend"))

    def test_existing_config_is_not_overwritten_from_container(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("preserved")
            with patch.object(services, "CONFIG", path), patch.object(services, "load_config"), patch.object(services, "command") as command:
                services.prepare()
            self.assertEqual(path.read_text(), "preserved")
            command.assert_not_called()

    def test_prepare_refuses_another_checkout(self):
        inspected = {"Mounts": [{"Destination": "/app", "Source": "/another/backend"}], "State": {"Running": True}}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(services, "CONFIG", Path(directory) / "absent.json"), patch.object(services, "command", return_value=SimpleNamespace(stdout=json.dumps([inspected]))) as command, self.assertRaises(ValueError):
                services.prepare()
            self.assertEqual(command.call_count, 1)

    def test_occupied_port_does_not_start_or_replace_any_process(self):
        def inspected(args, **kwargs):
            port = "5432/tcp" if args[-1].endswith("postgres") else "6379/tcp"
            host = "15432" if port == "5432/tcp" else "16379"
            return SimpleNamespace(stdout=json.dumps([{"State": {"Running": True}, "NetworkSettings": {"Ports": {port: [{"HostPort": host}]}}}]))

        with patch.object(services, "load_config"), patch.object(Path, "exists", return_value=True), patch.object(services, "command", side_effect=inspected) as command, patch.object(services, "definition", return_value={}), patch.object(services, "check_owner"), patch.object(services, "loaded", return_value=SimpleNamespace(returncode=1)), patch.object(services.socket, "socket") as sock:
            sock.return_value.__enter__.return_value.bind.side_effect = OSError("occupied")
            with self.assertRaisesRegex(ValueError, "Port 18000 is occupied"):
                services.start(["backend", "frontend"])
            self.assertEqual(command.call_count, 2)
            self.assertTrue(all(call.args[0][:2] == ["docker", "inspect"] for call in command.call_args_list))


if __name__ == "__main__":
    unittest.main()
