"""Given/When/Then tests of CI policy, never of application functionality."""

import copy
import hashlib
import io
import json
import os
import random
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import controls as gate


def result(severity="HIGH", kind="Vulnerabilities", status="FAIL"):
    finding = {"Severity": severity}
    if kind == "Misconfigurations":
        finding["Status"] = status
    return {"SchemaVersion": 2, "Results": [{"Target": "test", kind: [finding]}]}


class PolicyTests(unittest.TestCase):
    def test_given_unreadable_archive_stream_when_installing_then_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with tarfile.open(root / "gitleaks.tar.gz", "w:gz") as target:
                target.addfile(tarfile.TarInfo("gitleaks"), io.BytesIO())
            with (
                patch.object(gate, "download"),
                patch.object(tarfile.TarFile, "extractfile", return_value=None),
            ):
                with self.assertRaises(ValueError):
                    gate.install_tool("gitleaks", root)

    def test_given_cli_failure_when_invoked_then_no_exception_data_leaks(self):
        output = io.StringIO()
        with (
            patch.object(os, "environ", {**os.environ, "GITHUB_ACTIONS": "false"}),
            patch.object(sys, "argv", ["controls.py", "trivy"]),
            patch("sys.stdout", output),
        ):
            with self.assertRaises(SystemExit) as failure:
                runpy.run_path(str(gate.__file__), run_name="__main__")
        self.assertEqual(failure.exception.code, 1)
        self.assertIn("INCOMPLETE", output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())

    def test_given_config_inventory_when_validating_then_enumerate_only_safe_targets(self):
        value = {
            "lockfiles": ["composer.lock"],
            "dockerfiles": ["Dockerfile"],
            "npm_manifests": ["package.json"],
            "images": [{"dockerfile": "Dockerfile", "from_index": 0}],
        }
        config = gate.validate_config(value)
        self.assertEqual(config.images[0].from_index, 0)
        for path in ("../outside", "/etc/passwd", "C:/outside", "a\\b", "", None):
            with self.subTest(path=path), self.assertRaises(ValueError):
                gate.repository_path(path)
        for update in (
            {"images": []},
            {"lockfiles": []},
            {"lockfiles": ["x", "x"]},
            {"images": [{"dockerfile": "other", "from_index": 0}]},
            {"images": [{"dockerfile": "Dockerfile", "from_index": -1}]},
            {"images": [{"dockerfile": "Dockerfile", "from_index": True}]},
        ):
            with self.subTest(update=update), self.assertRaises(ValueError):
                gate.validate_config({**value, **update})

    def test_given_dockerfiles_when_selecting_base_images_then_reject_variables_or_missing_stages(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = gate.CoverageConfig(
                ("lock",), ("Dockerfile",), ("package.json",), (gate.ImageSpec("Dockerfile", 0),)
            )
            for content, valid in (
                ("FROM --platform=linux/amd64 php:8.3 AS base", True),
                ("FROM ${BASE}", False),
                ("USER root", False),
            ):
                (root / "Dockerfile").write_text(content, encoding="utf-8")
                if valid:
                    self.assertEqual(gate.base_images(config, root), ["php:8.3"])
                else:
                    with self.assertRaises(ValueError):
                        gate.base_images(config, root)

    def test_given_https_download_when_verified_then_write_only_matching_bytes(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.url = "https://example.invalid/binary"
        response.read.return_value = b"fixture"
        sha = hashlib.sha256(b"fixture").hexdigest()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(gate.urllib.request, "urlopen", return_value=response),
        ):
            destination = Path(directory) / "binary"
            gate.download(response.url, sha, destination)
            self.assertEqual(destination.read_bytes(), b"fixture")
            for url in ("http://example.invalid/binary",):
                with self.assertRaises(ValueError):
                    gate.download(url, sha, destination)
            response.url = "http://example.invalid/redirect"
            with self.assertRaises(ValueError):
                gate.download("https://example.invalid", sha, destination)
            response.url = "https://example.invalid"
            response.read.return_value = b"x" * 150_000_001
            with self.assertRaises(ValueError):
                gate.download(response.url, sha, destination)

    def test_given_tool_archive_when_installing_then_extract_only_expected_regular_binary(self):
        for kind in ("regular", "link", "oversized"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / "gitleaks.tar.gz"
                with tarfile.open(archive, "w:gz") as target:
                    member = tarfile.TarInfo("gitleaks")
                    if kind == "link":
                        member.type = tarfile.SYMTYPE
                        member.linkname = "../outside"
                    member.size = 0
                    target.addfile(member, io.BytesIO())
                with patch.object(gate, "download"):
                    if kind == "regular":
                        self.assertEqual(
                            gate.install_tool("gitleaks", root), str(root / "gitleaks")
                        )
                    elif kind == "link":
                        with self.assertRaises(ValueError):
                            gate.install_tool("gitleaks", root)
                    else:
                        # Exercise member-size validation without allocating a malicious archive.
                        with patch.object(
                            tarfile.TarFile,
                            "getmember",
                            return_value=Mock(size=200_000_001, isfile=lambda: True),
                        ):
                            with self.assertRaises(ValueError):
                                gate.install_tool("gitleaks", root)

    def test_given_sentinel_selftest_when_scanner_misses_it_then_stop_before_history(self):
        finding = [{"RuleID": "synthetic", "File": "fixture", "StartLine": 1}]
        for detected in (True, False):
            with self.subTest(detected=detected), tempfile.TemporaryDirectory() as directory:
                calls = [(finding, 23), ([], 0)] if detected else [([], 0)]
                with (
                    patch.object(gate, "install_tool", return_value="gitleaks"),
                    patch.object(gate, "download"),
                    patch.object(gate, "run_tool", side_effect=calls) as run,
                ):
                    if detected:
                        self.assertFalse(gate.scan_gitleaks(Path(directory))["blocked"])
                        self.assertEqual(run.call_count, 2)
                        sentinel = (
                            (Path(directory) / "fixture/fixture.txt").read_text().split("=", 1)[1]
                        )
                        self.assertEqual(len(sentinel), 40)
                        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", sentinel)
                    else:
                        with self.assertRaises(ValueError):
                            gate.scan_gitleaks(Path(directory))
                        self.assertEqual(run.call_count, 1)

    def test_given_trivy_selftest_when_scanner_misses_fixture_then_stop(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(gate, "install_tool", return_value="trivy"),
            patch.object(gate, "run_tool", return_value=({"SchemaVersion": 2, "Results": []}, 0)),
        ):
            config = gate.CoverageConfig(("lock",), ("Dockerfile",), ("package.json",), ())
            with self.assertRaises(ValueError):
                gate.scan_trivy(Path(directory), config)

    def test_given_all_scans_when_npm_lock_missing_then_fail_even_without_findings(self):
        filesystem = {
            "SchemaVersion": 2,
            "Results": [
                {"Target": "lock", "Class": "lang-pkgs"},
                {"Target": "Dockerfile", "Class": "config", "Type": "dockerfile"},
            ],
        }
        image = {
            "SchemaVersion": 2,
            "Metadata": {"ImageID": "sha256:" + "a" * 64},
            "Results": [{"Target": "os", "Class": "os-pkgs"}],
        }
        for has_lock in (True, False):
            with self.subTest(has_lock=has_lock), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "Dockerfile").write_text("FROM alpine:3.20", encoding="utf-8")
                if has_lock:
                    (root / "package-lock.json").write_text("{}", encoding="utf-8")
                config = gate.CoverageConfig(
                    ("lock",),
                    ("Dockerfile",),
                    ("package.json",),
                    (gate.ImageSpec("Dockerfile", 0),),
                )
                with (
                    patch.object(gate, "ROOT", root),
                    patch.object(gate, "install_tool", return_value="trivy"),
                    patch.object(
                        gate,
                        "run_tool",
                        side_effect=[
                            (result(kind="Misconfigurations"), 23),
                            (filesystem, 0),
                            (image, 0),
                        ],
                    ),
                ):
                    parsed = gate.scan_trivy(root, config)
                    self.assertEqual(parsed["blocked"], not has_lock)
                    self.assertEqual(parsed["unlocked_npm_manifests"], int(not has_lock))

    def test_given_hosted_runner_when_scan_completes_then_check_integrity_and_propagate_status(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configdir = root / ".github/security"
            configdir.mkdir(parents=True)
            (configdir / "coverage.json").write_text("{}", encoding="utf-8")
            config = gate.CoverageConfig(("lock",), ("Dockerfile",), ("package.json",), ())
            env = {
                **os.environ,
                "GITHUB_ACTIONS": "true",
                "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_WORKSPACE": str(root),
                "RUNNER_TEMP": directory,
            }
            for scanner, blocked in (("gitleaks", False), ("trivy", True)):
                with (
                    patch.object(os, "environ", env),
                    patch.object(gate, "ROOT", root),
                    patch.object(sys, "argv", ["controls.py", scanner]),
                    patch.object(sys, "platform", "linux"),
                    patch.object(gate.platform, "machine", return_value="x86_64"),
                    patch.object(gate, "snapshot", return_value={}),
                    patch.object(gate, "validate_config", return_value=config),
                    patch.object(gate, "scan_gitleaks", return_value={"blocked": blocked}),
                    patch.object(gate, "scan_trivy", return_value={"blocked": blocked}),
                    patch.object(gate, "publish_aggregate") as publish,
                ):
                    self.assertEqual(gate.main(), int(blocked))
                    self.assertTrue(publish.call_args[0][0]["checkout_unchanged"])
            with (
                patch.object(os, "environ", env),
                patch.object(gate, "ROOT", root),
                patch.object(sys, "argv", ["controls.py", "trivy"]),
                patch.object(sys, "platform", "win32"),
            ):
                with self.assertRaises(ValueError):
                    gate.main()

    def test_given_config_mode_when_building_arguments_then_no_package_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertNotIn("--list-all-pkgs", gate.trivy_args("trivy", Path(directory)))

    def test_given_malformed_image_metadata_when_parsing_then_reject_cleanly(self):
        for metadata in (None, [], "invalid", {"ImageID": 1}):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                gate.evaluate_trivy(
                    {"SchemaVersion": 2, "Results": [], "Metadata": metadata},
                    0,
                    image=True,
                )

    def test_given_boolean_schema_when_parsing_then_reject(self):
        with self.assertRaises(ValueError):
            gate.evaluate_trivy({"SchemaVersion": True, "Results": []}, 0)

    def test_given_empty_config_when_validating_then_fail_closed(self):
        with self.assertRaises(ValueError):
            gate.validate_config({})

    def test_given_exit_codes_when_crosschecking_counts_then_require_consistency(self):
        for code, count, valid in (
            (0, 0, True),
            (23, 1, True),
            (23, 100, True),
            (0, 1, False),
            (23, 0, False),
            (1, 0, False),
            (-1, 0, False),
            (True, 0, False),
        ):
            with self.subTest(code=code, count=count):
                if valid:
                    gate.check_exit(code, count)
                else:
                    with self.assertRaises(ValueError):
                        gate.check_exit(code, count)

    def test_given_pinned_bytes_when_verifying_then_detect_any_change(self):
        data = b"official fixture"
        sha = hashlib.sha256(data).hexdigest()
        gate.verify_bytes(data, sha)
        for invalid in (sha[:-1], "z" * 64, "0" * 64):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                gate.verify_bytes(data, invalid)

    def test_given_secret_reports_when_evaluating_then_block_findings(self):
        self.assertEqual(gate.evaluate_gitleaks([], 0), {"secret_findings": 0, "blocked": False})
        row = {
            "RuleID": "synthetic",
            "File": "fixture",
            "StartLine": 1,
            "Secret": "not-published",
        }
        summary = gate.evaluate_gitleaks([row], 23)
        self.assertTrue(summary["blocked"])
        self.assertNotIn("not-published", json.dumps(summary))
        for bad in (
            None,
            {},
            [None],
            [{}],
            [{**row, "StartLine": 0}],
            [{**row, "StartLine": True}],
            [{**row, "File": ""}],
            [{**row, "RuleID": 1}],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gate.evaluate_gitleaks(bad, 23)

    def test_given_each_severity_when_evaluating_then_block_unknown_high_critical(self):
        for severity in gate.SEVERITIES:
            with self.subTest(severity=severity):
                parsed = gate.evaluate_trivy(result(severity), 23)
                self.assertEqual(parsed["blocked"], severity in ("UNKNOWN", "HIGH", "CRITICAL"))
                self.assertEqual(parsed["counts"][severity], 1)

    def test_given_configuration_status_when_evaluating_then_do_not_hide_suppression(
        self,
    ):
        self.assertFalse(
            gate.evaluate_trivy(result(kind="Misconfigurations", status="PASS"), 0)["blocked"]
        )
        self.assertTrue(gate.evaluate_trivy(result(kind="Misconfigurations"), 23)["blocked"])
        for status in ("EXCEPTION", "UNKNOWN", "", None):
            with self.subTest(status=status), self.assertRaises(ValueError):
                gate.evaluate_trivy(result(kind="Misconfigurations", status=status), 0)

    def test_given_declared_targets_when_report_omits_them_then_block(self):
        data = {
            "SchemaVersion": 2,
            "Results": [
                {"Target": "/checkout/app/composer.lock", "Class": "lang-pkgs"},
                {"Target": "app/Dockerfile", "Class": "config", "Type": "dockerfile"},
            ],
        }
        parsed = gate.evaluate_trivy(
            data, 0, locks=["app/composer.lock"], dockerfiles=["app/Dockerfile"]
        )
        self.assertEqual(parsed["lockfiles"], 1)
        self.assertEqual(parsed["dockerfiles"], 1)
        for rows in (data["Results"][:1], data["Results"][1:], []):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                gate.evaluate_trivy(
                    {"SchemaVersion": 2, "Results": rows},
                    0,
                    locks=["app/composer.lock"],
                    dockerfiles=["app/Dockerfile"],
                )

    def test_given_image_when_scanning_then_require_identity_and_os_packages(self):
        data = {
            "SchemaVersion": 2,
            "Metadata": {"ImageID": "sha256:" + "a" * 64},
            "Results": [{"Target": "os", "Class": "os-pkgs"}],
        }
        self.assertFalse(gate.evaluate_trivy(data, 0, image=True)["blocked"])
        invalid = copy.deepcopy(data)
        invalid["Results"] = []
        with self.assertRaises(ValueError):
            gate.evaluate_trivy(invalid, 0, image=True)
        invalid = copy.deepcopy(data)
        invalid["Metadata"]["ImageID"] = "sha256:invalid"
        with self.assertRaises(ValueError):
            gate.evaluate_trivy(invalid, 0, image=True)

    def test_given_malformed_reports_when_parsing_then_fail_closed(self):
        bad = (
            None,
            [],
            {},
            {"SchemaVersion": 2, "Results": None},
            {"SchemaVersion": 2, "Results": [1]},
            {"SchemaVersion": 2, "Results": [{"Target": 1}]},
            result("NEW-SEVERITY"),
            {"SchemaVersion": 2, "Results": [{"Target": "x", "Vulnerabilities": {}}]},
            {"SchemaVersion": 2, "Results": [{"Target": "x", "Vulnerabilities": [1]}]},
        )
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError):
                gate.evaluate_trivy(value, 0)

    def test_given_generated_json_values_when_parsing_then_no_unhandled_type_crashes(
        self,
    ):
        rng = random.Random(9917)
        atoms = [None, True, False, -1, 0, 2, "", "x", [], {}]
        for _ in range(250):
            data = {
                "SchemaVersion": rng.choice(atoms),
                "Results": rng.choice(atoms),
                "Metadata": rng.choice(atoms),
            }
            try:
                parsed = gate.evaluate_trivy(data, 0, image=True)
            except ValueError:
                continue
            self.assertIsInstance(parsed["blocked"], bool)

    def test_given_local_run_when_invoking_entrypoint_then_refuse(self):
        with (
            patch.object(os, "environ", {**os.environ, "GITHUB_ACTIONS": "false"}),
            patch("sys.argv", ["controls.py", "trivy"]),
        ):
            with self.assertRaises(ValueError):
                gate.main()

    def test_given_download_or_tool_errors_when_running_then_keep_raw_details_private(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
                with self.assertRaises(ValueError):
                    gate.run_tool(["unavailable"], report)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
                with self.assertRaises(ValueError):
                    gate.run_tool(["unavailable"], report)
                report.write_text("[]", encoding="utf-8")
                self.assertEqual(gate.run_tool(["fixture"], report), ([], 0))

    def test_given_temp_repository_when_content_changes_then_integrity_check_rejects(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            (root / "fixture").write_text("before", encoding="utf-8")
            before = gate.snapshot(root)
            gate.ensure_unchanged(before, root)
            (root / "fixture").write_text("after", encoding="utf-8")
            with self.assertRaises(ValueError):
                gate.ensure_unchanged(before, root)

    def test_given_aggregate_when_published_then_only_summary_is_written(self):
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            output = io.StringIO()
            with (
                patch.object(os, "environ", {**os.environ, "GITHUB_STEP_SUMMARY": str(summary)}),
                patch("sys.stdout", output),
            ):
                gate.publish_aggregate({"blocked": True, "secret_findings": 1})
            self.assertIn("BLOCKED", summary.read_text())
            self.assertNotIn("RuleID", output.getvalue())


if __name__ == "__main__":
    unittest.main()
