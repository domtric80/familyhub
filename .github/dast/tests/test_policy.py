import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

DIRECTORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DIRECTORY))
import policy
import hooks


def coverage():
    paths = list(policy.REQUIRED_PATHS) + ["/assets/app.js", "/assets/app.css"]
    return {"target": policy.TARGET, "completed": True, "active_scans": 0, "passive_remaining": 0,
            "urls": [policy.TARGET + path for path in paths],
            "responses": [{"url": policy.TARGET + path, "method": "GET", "status": policy.EXPECTED_STATUS.get(path, 200)}
                          for path in paths]}


def report(risk=None):
    alerts = [] if risk is None else [{"riskcode": str(risk), "evidence": "DO-NOT-PUBLISH-TOKEN"}]
    return {"@version": "2.17.1", "site": [{"@name": policy.TARGET, "alerts": alerts}]}


def compose():
    project = "fh-zap-123-1"
    services = {name: {"networks": {"dependencies" if name == "dependencies" else "scan": None}}
                for name in ("dependencies", "postgres", "app", "frontend", "web", "zap")}
    services["app"]["environment"] = {"DB_HOST": "postgres", "DB_DATABASE": "familyhub_dast",
        "APP_ENV": "production", "APP_DEBUG": "false", "MAIL_MAILER": "array", "QUEUE_CONNECTION": "sync"}
    return {"services": services, "networks": {
        "scan": {"name": project + "_scan", "internal": True},
        "dependencies": {"name": project + "_dependencies"}},
        "volumes": {"vendor": {"name": project + "_vendor"}}}


class PolicyTests(unittest.TestCase):
    def test_hook_loads_with_the_official_zap_loader_without_file_metadata(self):
        from importlib.machinery import SourceFileLoader
        from types import ModuleType
        loader = SourceFileLoader("zap_hooks_fixture", str(DIRECTORY / "hooks.py"))
        module = ModuleType(loader.name)
        loader.exec_module(module)
        self.assertTrue(callable(module.zap_started))
        self.assertTrue(callable(module.zap_pre_shutdown))

    def test_infrastructure_diagnostics_cannot_echo_log_content(self):
        with tempfile.TemporaryDirectory() as root:
            raw = Path(root) / "raw"
            raw.mkdir()
            raw.with_name("raw-zap.log").write_text('Traceback: DO-NOT-PUBLISH-TOKEN\nFile "/zap/config/hooks.py", line 12\nModuleNotFoundError: https://private.example/secret\nFAMILYHUB_SCOPE_REJECTED=declared_static\nFAMILYHUB_SCOPE_REJECTED=DO-NOT-PUBLISH-TOKEN\n')
            diagnostic = policy.safe_diagnostics(raw, 3)
            self.assertEqual(diagnostic["integration_frames"], ["hooks.py:12"])
            self.assertIn("python_import", diagnostic["categories"])
            self.assertEqual(diagnostic["scope_rejections"], ["declared_static"])
            self.assertNotIn("DO-NOT-PUBLISH", json.dumps(diagnostic))
            self.assertNotIn("private.example", json.dumps(diagnostic))

    def test_host_outputs_are_outside_scanner_writable_bind(self):
        raw = Path(tempfile.gettempdir()) / "familyhub-zap"
        self.assertNotEqual(policy.summary_path(raw).parent, raw)
        self.assertIn('> "${DAST_OUTPUT_DIR}-zap.log"', (DIRECTORY / "run.sh").read_text())

    def test_scanner_control_api_is_restricted_to_loopback(self):
        import re
        script = (DIRECTORY / "run.sh").read_text()
        pattern = re.search(r"api[.]addrs[.]addr[.]name=([^ ]+)", script).group(1)
        self.assertIn("api.addrs.addr.regex=true", script)
        for value in ("127.0.0.1", "::1", "0:0:0:0:0:0:0:1", "localhost", "zap"):
            self.assertIsNotNone(re.fullmatch(pattern, value))
        for value in ("172.18.0.2", "web", "app", "127.0.0.1.evil", "localhost.evil"):
            self.assertIsNone(re.fullmatch(pattern, value))

    def test_evaluation_failure_categories_are_fixed_not_exception_text(self):
        self.assertEqual(policy.EVALUATION_FAILURES.get("Compiled frontend assets were not scanned", "invalid_data"), "compiled_assets")
        self.assertEqual(policy.EVALUATION_FAILURES.get("DO-NOT-PUBLISH-TOKEN", "invalid_data"), "invalid_data")

    def test_coverage_diagnostics_contain_only_numeric_statuses_not_http_data(self):
        with tempfile.TemporaryDirectory() as directory:
            sample = coverage()
            sample["responses"][0]["url"] += "?DO-NOT-PUBLISH-TOKEN"
            sample["responses"][0]["body"] = "DO-NOT-PUBLISH-TOKEN"
            (Path(directory) / "coverage.json").write_text(json.dumps(sample))
            result = policy.coverage_diagnostics(Path(directory))
            self.assertEqual(result, {"required_route_statuses": [[200], [200], [200], [200], [401]]})
            self.assertNotIn("DO-NOT-PUBLISH", json.dumps(result))
            self.assertNotIn("http://", json.dumps(result))

    def test_complete_clean_passive_scan(self):
        result = policy.evaluate(report(), coverage(), 0)
        self.assertFalse(result["blocked"])
        self.assertEqual(result["required_routes"], 5)

    def test_canonical_origin_without_slash_is_the_same_root(self):
        sample = coverage()
        sample["urls"][0] = policy.TARGET
        sample["responses"][0]["url"] = policy.TARGET
        self.assertEqual(policy.evaluate(report(), sample, 0)["required_routes"], 5)

    def test_high_findings_block(self):
        self.assertTrue(policy.evaluate(report(3), coverage(), 2)["blocked"])

    def test_lower_risks_are_counted_not_hidden(self):
        for risk in range(3):
            result = policy.evaluate(report(risk), coverage(), 2)
            self.assertFalse(result["blocked"])
            self.assertEqual(result["counts"][policy.RISKS[risk]], 1)

    def test_scanner_error_timeout_and_unexpected_fail_exit_block(self):
        for code in (None, True, 1, 3, 124, 137, -1):
            with self.assertRaises(ValueError):
                policy.evaluate(report(), coverage(), code)

    def test_no_report_and_invalid_report_cannot_pass(self):
        for value in (None, {}, {"@version": "2.17.1", "site": {}},
                      {"@version": "2.17.1", "site": [{"@name": policy.TARGET, "alerts": None}]}):
            with self.assertRaises(ValueError):
                policy.evaluate(value, coverage(), 0)

    def test_no_coverage_or_incomplete_scanner_cannot_pass(self):
        for key, value in (("completed", False), ("target", "https://production.example"),
                           ("active_scans", 1), ("active_scans", False),
                           ("passive_remaining", 1), ("urls", []), ("responses", [])):
            sample = coverage()
            sample[key] = value
            with self.assertRaises(ValueError):
                policy.evaluate(report(), sample, 0)

    def test_login_only_scan_cannot_pass(self):
        sample = coverage()
        sample["responses"] = sample["responses"][:2]
        with self.assertRaises(ValueError):
            policy.evaluate(report(), sample, 0)

    def test_frontend_and_api_success_must_be_observed_by_zap(self):
        for index in range(5):
            sample = coverage()
            sample["responses"][index]["status"] = 500
            with self.assertRaises(ValueError):
                policy.evaluate(report(), sample, 0)

    def test_authenticated_response_is_not_accepted_as_anonymous_401(self):
        sample = coverage()
        sample["responses"][4]["status"] = 200
        with self.assertRaises(ValueError):
            policy.evaluate(report(), sample, 0)

    def test_one_expected_response_cannot_hide_a_later_auth_bypass_or_error(self):
        for status in (200, 500):
            sample = coverage()
            sample["responses"].append({"url": policy.TARGET + "/api/auth/me", "method": "GET", "status": status})
            with self.assertRaises(ValueError):
                policy.evaluate(report(), sample, 0)

    def test_missing_compiled_assets_cannot_pass(self):
        sample = coverage()
        sample["urls"] = sample["urls"][:-1]
        with self.assertRaises(ValueError):
            policy.evaluate(report(), sample, 0)

    def test_asset_error_responses_cannot_pass(self):
        sample = coverage()
        sample["responses"][-1]["status"] = 500
        with self.assertRaises(ValueError):
            policy.evaluate(report(), sample, 0)

    def test_external_targets_and_destructive_paths_are_not_allowed(self):
        for url in ("https://web/", "http://web.evil/", "http://web@evil/", "http://web:8100/",
                    "http://example.org/", "http://web/api/auth/logout", "http://web/api/admin/users",
                    "http://web/assets/../logout", "http://web/assets/%2e%2e/logout"):
            self.assertFalse(policy.allowed_url(url), url)

    def test_post_method_cannot_pass(self):
        sample = coverage()
        sample["responses"][0]["method"] = "POST"
        with self.assertRaises(ValueError):
            policy.evaluate(report(), sample, 0)

    def test_external_report_site_cannot_pass(self):
        sample = report()
        sample["site"][0]["@name"] = "http://external.example"
        with self.assertRaises(ValueError):
            policy.evaluate(sample, coverage(), 0)

    def test_unknown_alert_risk_cannot_pass(self):
        for risk in ("unknown", -1, 4, None):
            sample = report(1)
            sample["site"][0]["alerts"][0]["riskcode"] = risk
            with self.assertRaises(ValueError):
                policy.evaluate(sample, coverage(), 0)

    def test_summary_never_prints_finding_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory) / "raw"
            directory.mkdir()
            result = policy.evaluate(report(3), coverage(), 2)
            policy.summary_path(directory).write_text(json.dumps(result))
            path = directory / "public.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(path)}):
                policy.write_summary(directory)
            text = path.read_text()
            self.assertIn("BLOCKED", text)
            self.assertNotIn("DO-NOT-PUBLISH-TOKEN", text)
            self.assertNotIn("http://web", text)

    def test_missing_result_is_marked_incomplete(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory) / "raw"
            directory.mkdir()
            path = directory / "summary.md"
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(path)}):
                policy.write_summary(directory)
            self.assertIn("INCOMPLETE", path.read_text())

    def test_context_is_fixed_and_read_only_in_scope(self):
        root = ET.parse(DIRECTORY / "familyhub.context").getroot()
        # Exact serialization key from ZAP Context.CONTEXT_CONFIG_INC_REGEXES.
        scope = root.find("context/incregexes").text
        import re
        self.assertTrue(re.fullmatch(scope, "http://web/api/health"))
        self.assertIsNone(re.fullmatch(scope, "https://production.example/"))
        self.assertIsNone(re.fullmatch(scope, "http://web/api/auth/logout"))

    def test_compose_policy_accepts_only_disposable_project(self):
        policy.validate_compose(compose(), "fh-zap-123-1", DIRECTORY.parents[1], "/tmp/reports")

    def test_shared_runtime_network_and_published_port_are_rejected(self):
        for mutate in (
            lambda c: c["services"]["web"].update(ports=[{"published": "80"}]),
            lambda c: c["networks"]["scan"].update(internal=False),
            lambda c: c["networks"]["scan"].update(external=True),
            lambda c: c["services"]["zap"].update(networks={"dependencies": None}),
            lambda c: c["services"]["app"]["environment"].update(DB_HOST="shared-db"),
            lambda c: c["volumes"]["vendor"].update(name="production_vendor"),
            lambda c: c["services"]["zap"].update(privileged=True),
            lambda c: c["services"]["app"].update(volumes=[{"type": "bind", "source": "/var/run/docker.sock", "target": "/socket"}]),
            lambda c: c["services"]["app"].update(volumes=[{"type": "bind", "source": "/production", "target": "/var/www/html", "read_only": True}]),
        ):
            sample = compose()
            mutate(sample)
            with self.assertRaises(ValueError):
                policy.validate_compose(sample, "fh-zap-123-1", DIRECTORY.parents[1], "/tmp/reports")

    def test_hook_seeds_only_gets_and_disables_form_submission(self):
        from unittest.mock import Mock
        zap = Mock()
        zap.replacer.add_rule.return_value = "OK"
        hooks.zap_started(zap, "http://web/")
        hooks.zap_tuned(zap)
        hooks.zap_access_target(zap, "http://web/")
        zap.spider.set_option_post_form.assert_called_once_with(False)
        zap.spider.set_option_process_form.assert_called_once_with(False)
        self.assertEqual(zap.core.access_url.call_count, 5)
        for call in zap.core.access_url.call_args_list:
            self.assertTrue(policy.allowed_url(call.args[0]))
            self.assertFalse(call.kwargs["followredirects"])
        with self.assertRaises(ValueError):
            hooks.zap_started(zap, "https://production.example/")

    def test_json_request_header_is_scoped_and_never_changes_responses(self):
        import re
        from unittest.mock import Mock
        zap = Mock()
        zap.replacer.add_rule.return_value = "OK"
        hooks.zap_tuned(zap)
        rule = zap.replacer.add_rule.call_args.kwargs
        self.assertEqual((rule["matchtype"], rule["matchstring"], rule["replacement"], rule["method"]),
                         ("REQ_HEADER", "Accept", "application/json", "GET"))
        for path in policy.REQUIRED_PATHS[2:]:
            self.assertIsNotNone(re.fullmatch(rule["url"], policy.TARGET + path))
        for url in ("http://web/", "http://web/api/admin/users", "https://production.example/api/health"):
            self.assertIsNone(re.fullmatch(rule["url"], url))
        zap.replacer.add_rule.return_value = "error"
        with self.assertRaises(ValueError):
            hooks.zap_tuned(zap)

    def test_completion_hook_retains_no_http_bodies_or_tokens(self):
        from unittest.mock import Mock
        zap = Mock()
        zap.core.urls.return_value = coverage()["urls"]
        zap.core.messages.return_value = [{"type": "15", "timestamp": "1", "requestHeader": "GET http://web/ HTTP/1.1\r\n",
            "responseHeader": "HTTP/1.1 200 OK\r\nSet-Cookie: DO-NOT-PUBLISH-TOKEN\r\n",
            "responseBody": "DO-NOT-PUBLISH-TOKEN"}]
        zap.ascan.scans = []
        zap.pscan.records_to_scan = "0"
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(hooks, "OUTPUT", Path(directory)):
                hooks.zap_pre_shutdown(zap)
            proof = (Path(directory) / "coverage.json").read_text()
            self.assertNotIn("DO-NOT-PUBLISH-TOKEN", proof)
            self.assertEqual(json.loads(proof)["active_scans"], 0)

    def test_history_proves_requests_not_synthetic_site_tree_parents(self):
        from unittest.mock import Mock
        zap = Mock()
        zap.core.urls.return_value = coverage()["urls"] + ["http://web/api", "http://web/api/auth", "http://web/assets"]
        zap.core.messages.return_value = [{"type": "2", "timestamp": "1", "requestHeader": f"{r['method']} {r['url']} HTTP/1.1\r\n",
            "responseHeader": f"HTTP/1.1 {r['status']} status\r\n"} for r in coverage()["responses"]]
        zap.core.messages.return_value += [{"type": "0", "timestamp": "0", "requestHeader": "GET http://web/api HTTP/1.1\r\n"}]
        zap.ascan.scans = []
        zap.pscan.records_to_scan = "0"
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(hooks, "OUTPUT", Path(directory)):
                hooks.zap_pre_shutdown(zap)
            proof = json.loads((Path(directory) / "coverage.json").read_text())
            self.assertFalse(policy.evaluate(report(), proof, 0)["blocked"])
        self.assertNotIn("baseurl", zap.core.messages.call_args.kwargs)
        zap.core.messages.return_value.append({"type": "1", "timestamp": "1", "requestHeader": "GET http://foreign.example/ HTTP/1.1\r\n", "responseHeader": "HTTP/1.1 200 OK\r\n"})
        with self.assertRaises(ValueError):
            hooks.zap_pre_shutdown(zap)

    def test_synthetic_history_cannot_provide_http_coverage(self):
        from unittest.mock import Mock
        zap = Mock()
        zap.core.urls.return_value = coverage()["urls"]
        zap.core.messages.return_value = [{"type": "0", "timestamp": "0", "requestHeader": f"GET {url} HTTP/1.1\r\n",
            "responseHeader": "HTTP/1.1 200 OK\r\n"} for url in coverage()["urls"]]
        zap.ascan.scans = []
        zap.pscan.records_to_scan = "0"
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(hooks, "OUTPUT", Path(directory)):
                hooks.zap_pre_shutdown(zap)
            proof = json.loads((Path(directory) / "coverage.json").read_text())
            with self.assertRaises(ValueError):
                policy.evaluate(report(), proof, 0)
        for kind, timestamp in (("0", "1"), ("3", "1"), ("8", "1"), ("2", "0"), ("unknown", "1")):
            zap.core.messages.return_value = [{"type": kind, "timestamp": timestamp}]
            with self.assertRaises(ValueError):
                hooks.zap_pre_shutdown(zap)


if __name__ == "__main__":
    unittest.main()
