"""Read-only security gates. Raw evidence stays outside checkout and public logs."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

ROOT = Path(__file__).resolve().parents[2]
SEVERITIES = ("UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL")
SPECS = {
    "gitleaks": (
        "https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz",
        "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb",
    ),
    "trivy": (
        "https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz",
        "c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6",
    ),
}
CONFIG_URL = "https://raw.githubusercontent.com/gitleaks/gitleaks/v8.30.1/config/gitleaks.toml"
CONFIG_SHA = "e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf"


class SecretResult(TypedDict):
    secret_findings: int
    blocked: bool


class TrivyResult(TypedDict):
    counts: dict[str, int]
    lockfiles: int
    dockerfiles: int
    blocked: bool


@dataclass(frozen=True)
class ImageSpec:
    dockerfile: str
    from_index: int


@dataclass(frozen=True)
class CoverageConfig:
    lockfiles: tuple[str, ...]
    dockerfiles: tuple[str, ...]
    npm_manifests: tuple[str, ...]
    images: tuple[ImageSpec, ...]


def mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("Expected JSON object")
    return {k: v for k, v in value.items()}


def sequence(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("Expected JSON array")
    return list(value)


def text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Expected non-empty text")
    return value


def repository_path(value: object) -> str:
    path = text(value)
    if (
        not re.fullmatch(r"[A-Za-z0-9_./-]+", path)
        or path.startswith("/")
        or ".." in path.split("/")
    ):
        raise ValueError("Only repository-relative paths allowed")
    return path


def validate_config(value: object) -> CoverageConfig:
    config = mapping(value)
    groups: dict[str, tuple[str, ...]] = {}
    for key in ("lockfiles", "dockerfiles", "npm_manifests"):
        paths = tuple(repository_path(item) for item in sequence(config.get(key)))
        if not paths or len(set(paths)) != len(paths):
            raise ValueError("Missing or duplicate coverage targets")
        groups[key] = paths
    images = []
    for raw in sequence(config.get("images")):
        item = mapping(raw)
        path = repository_path(item.get("dockerfile"))
        index = item.get("from_index")
        if type(index) is not int or index < 0 or path not in groups["dockerfiles"]:
            raise ValueError("Invalid image coverage target")
        images.append(ImageSpec(path, index))
    if not images:
        raise ValueError("No base images configured")
    return CoverageConfig(
        groups["lockfiles"],
        groups["dockerfiles"],
        groups["npm_manifests"],
        tuple(images),
    )


def verify_bytes(data: bytes, expected: str) -> None:
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Pinned tool checksum mismatch")


def download(url: str, sha: str, destination: Path) -> None:
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    with urllib.request.urlopen(url, timeout=90) as response:
        if not response.url.startswith("https://"):
            raise ValueError("HTTPS required")
        data = response.read(150_000_001)
    if len(data) > 150_000_000:
        raise ValueError("Unexpected download size")
    verify_bytes(data, sha)
    destination.write_bytes(data)


def install_tool(name: str, directory: Path) -> str:
    print("SECURITY_STAGE=install-" + name)
    url, sha = SPECS[name]
    archive = directory / (name + ".tar.gz")
    download(url, sha, archive)
    binary = directory / name
    with tarfile.open(archive, "r:gz") as source:
        member = source.getmember(name)
        if not member.isfile() or member.size > 200_000_000:
            raise ValueError("Unexpected binary member")
        stream = source.extractfile(member)
        if stream is None:
            raise ValueError("Missing binary stream")
        with stream:
            binary.write_bytes(stream.read())
    binary.chmod(0o700)
    return str(binary)


def run_tool(arguments: list[str], report: Path, timeout: int = 600) -> tuple[object, int]:
    # Report names are fixed by this module; never echo command output or repository targets.
    print("SECURITY_STAGE=" + report.stem)
    with report.with_suffix(".log").open("wb") as log:
        process = subprocess.run(
            arguments,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    if process.returncode not in (0, 23):
        raise ValueError("Scanner execution failed")
    if not report.is_file():
        raise ValueError("Scanner did not create its report")
    data: object = json.loads(report.read_text(encoding="utf-8-sig"))
    return data, process.returncode


def check_exit(code: int, finding_count: int) -> None:
    if type(code) is not int or code not in (0, 23) or (code == 23) != (finding_count > 0):
        raise ValueError("Scanner exit/report mismatch")


def evaluate_gitleaks(report: object, code: int) -> SecretResult:
    rows = sequence(report)
    for raw in rows:
        row = mapping(raw)
        text(row.get("RuleID"))
        text(row.get("File"))
        line = row.get("StartLine")
        if type(line) is not int or line < 1:
            raise ValueError("Invalid secret location")
    check_exit(code, len(rows))
    return {"secret_findings": len(rows), "blocked": bool(rows)}


def count_findings(row: dict[str, object], counts: dict[str, int]) -> None:
    for kind in ("Vulnerabilities", "Misconfigurations"):
        entries = row.get(kind)
        for raw in sequence([] if entries is None else entries):
            finding = mapping(raw)
            if kind == "Misconfigurations":
                if finding.get("Status") == "PASS":
                    continue
                if finding.get("Status") != "FAIL":
                    raise ValueError("Suppressed or invalid configuration finding")
            severity = text(finding.get("Severity"))
            if severity not in counts:
                raise ValueError("Unknown risk encoding")
            counts[severity] += 1


def evaluate_trivy(
    report: object,
    code: int,
    locks: Sequence[str] = (),
    dockerfiles: Sequence[str] = (),
    image: bool = False,
) -> TrivyResult:
    data = mapping(report)
    if type(data.get("SchemaVersion")) is not int or data["SchemaVersion"] != 2:
        raise ValueError("Invalid Trivy schema")
    rows = [mapping(raw) for raw in sequence(data.get("Results"))]
    if image:
        identity = text(mapping(data.get("Metadata")).get("ImageID"))
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", identity):
            raise ValueError("Missing analyzed image identity")
        if not any(row.get("Class") == "os-pkgs" for row in rows):
            raise ValueError("Missing OS package coverage")
    counts = dict.fromkeys(SEVERITIES, 0)
    covered_locks: set[str] = set()
    covered_dockerfiles: set[str] = set()
    for row in rows:
        target = text(row.get("Target")).replace("\\", "/")
        if row.get("Class") == "lang-pkgs":
            covered_locks.update(
                path for path in locks if target == path or target.endswith("/" + path)
            )
        if row.get("Class") == "config" and row.get("Type") == "dockerfile":
            covered_dockerfiles.update(
                path for path in dockerfiles if target == path or target.endswith("/" + path)
            )
        count_findings(row, counts)
    if covered_locks != set(locks) or covered_dockerfiles != set(dockerfiles):
        raise ValueError("Expected dependency/configuration coverage missing")
    check_exit(code, sum(counts.values()))
    return {
        "counts": counts,
        "lockfiles": len(covered_locks),
        "dockerfiles": len(covered_dockerfiles),
        "blocked": any(counts[level] for level in ("UNKNOWN", "HIGH", "CRITICAL")),
    }


def snapshot(directory: Path) -> dict[str, str]:
    names = subprocess.check_output(
        ["git", "-C", str(directory), "ls-files", "-co", "--exclude-standard", "-z"]
    )
    result = {}
    for raw in sorted(set(names.split(b"\0")) - {b""}):
        name = os.fsdecode(raw)
        path = directory / name
        data = ("symlink:" + os.readlink(path)).encode() if path.is_symlink() else path.read_bytes()
        result[name] = hashlib.sha256(data).hexdigest()
    return result


def ensure_unchanged(before: dict[str, str], directory: Path) -> None:
    if snapshot(directory) != before:
        raise ValueError("Repository content changed during read-only scan")


def base_images(config: CoverageConfig, root: Path) -> list[str]:
    images = []
    for item in config.images:
        refs = re.findall(
            r"^FROM\s+(?:--platform=\S+\s+)?(\S+)",
            (root / item.dockerfile).read_text(),
            re.I | re.M,
        )
        if item.from_index >= len(refs):
            raise ValueError("Declared base image is missing")
        ref = refs[item.from_index]
        if not re.fullmatch(r"[a-zA-Z0-9_./:@-]+", ref):
            raise ValueError("Unsupported base image reference")
        images.append(ref)
    return images


def trivy_args(binary: str, directory: Path) -> list[str]:
    config = directory / "trivy.yaml"
    config.write_text("{}\n", encoding="utf-8")
    ignore = directory / "empty-trivyignore"
    ignore.write_text("", encoding="utf-8")
    return [
        "--config",
        str(config),
        "--ignorefile",
        str(ignore),
        "--cache-dir",
        str(directory / "cache"),
        "--format",
        "json",
        "--exit-code",
        "23",
        "--timeout",
        "8m",
    ]


def scan_gitleaks(directory: Path) -> dict[str, object]:
    binary = install_tool("gitleaks", directory)
    config = directory / "gitleaks.toml"
    download(CONFIG_URL, CONFIG_SHA, config)
    ignore = directory / "empty-gitleaksignore"
    ignore.write_text("", encoding="utf-8")
    common = [
        "--config",
        str(config),
        "--gitleaks-ignore-path",
        str(ignore),
        "--ignore-gitleaks-allow",
        "--redact=100",
        "--report-format",
        "json",
        "--exit-code",
        "23",
        "--log-level",
        "error",
        "--no-banner",
    ]
    fixture = directory / "fixture"
    fixture.mkdir()
    # Synthetic local-only sentinel, never a real credential or token validation request.
    # Avoid the upstream global stopword "abcdefghijklmnopqrstuvwxyz" in the old fixture.
    sentinel = "ghp_" + hashlib.sha256(b"local-only-scanner-canary-never-issued").hexdigest()[:36]
    (fixture / "fixture.txt").write_text("github_token=" + sentinel, encoding="utf-8")
    report = directory / "gitleaks-selftest.json"
    data, code = run_tool(
        [binary, "dir", str(fixture), *common, "--report-path", str(report)], report
    )
    if not evaluate_gitleaks(data, code)["blocked"]:
        raise ValueError("Secret scanner self-test did not detect the sentinel")
    report = directory / "gitleaks-history.json"
    data, code = run_tool(
        [
            binary,
            "git",
            str(ROOT),
            *common,
            "--log-opts=--all",
            "--report-path",
            str(report),
        ],
        report,
        timeout=900,
    )
    parsed = evaluate_gitleaks(data, code)
    return {
        "selftest": True,
        "secret_findings": parsed["secret_findings"],
        "blocked": parsed["blocked"],
    }


def scan_trivy(directory: Path, config: CoverageConfig) -> dict[str, object]:
    binary = install_tool("trivy", directory)
    common = trivy_args(binary, directory)
    fixture = directory / "fixture"
    fixture.mkdir()
    (fixture / "Dockerfile").write_text("FROM alpine:3.20\nUSER root\n", encoding="utf-8")
    report = directory / "trivy-selftest.json"
    data, code = run_tool(
        [
            binary,
            "config",
            *common,
            "--include-non-failures",
            "--output",
            str(report),
            str(fixture),
        ],
        report,
    )
    if not evaluate_trivy(data, code)["blocked"]:
        raise ValueError("Configuration scanner self-test did not detect the insecure fixture")
    report = directory / "trivy-filesystem.json"
    data, code = run_tool(
        [
            binary,
            "fs",
            *common,
            "--list-all-pkgs",
            "--scanners",
            "vuln,misconfig",
            "--include-non-failures",
            "--skip-dirs",
            ".git",
            "--output",
            str(report),
            str(ROOT),
        ],
        report,
    )
    fs = evaluate_trivy(data, code, locks=config.lockfiles, dockerfiles=config.dockerfiles)
    images = []
    for index, ref in enumerate(base_images(config, ROOT)):
        report = directory / ("trivy-base-" + str(index) + ".json")
        data, code = run_tool(
            [
                binary,
                "image",
                *common,
                "--list-all-pkgs",
                "--image-src",
                "remote",
                "--scanners",
                "vuln",
                "--output",
                str(report),
                ref,
            ],
            report,
        )
        images.append(evaluate_trivy(data, code, image=True))
    missing_npm_locks = sum(
        not (ROOT / path).with_name("package-lock.json").is_file() for path in config.npm_manifests
    )
    return {
        "selftest": True,
        "filesystem": fs,
        "base_images": images,
        "unlocked_npm_manifests": missing_npm_locks,
        "blocked": bool(
            fs["blocked"] or any(row["blocked"] for row in images) or missing_npm_locks
        ),
    }


def publish_aggregate(result: dict[str, object]) -> None:
    # Constructed by this module from fixed keys and numeric/boolean aggregates only.
    output = json.dumps(result, sort_keys=True)
    print("SECURITY_AGGREGATE=" + output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write("## Read-only security controls\n\n")
        summary.write(
            "BLOCKED: findings or dependency coverage gaps require private triage.\n\n"
            if result["blocked"]
            else "COMPLETED within the documented scan scope.\n\n"
        )
        summary.write(
            "Checkout integrity verified. No application, database, deploy or release was executed.\n\n"
        )
        summary.write("Raw logs/reports are runner-local only, not archived publicly.\n\n")
        summary.write("```json\n" + output + "\n```\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scanner", choices=("gitleaks", "trivy"))
    args = parser.parse_args()
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or Path(os.environ["GITHUB_WORKSPACE"]).resolve() != ROOT
    ):
        raise ValueError("This runner entry point is GitHub-hosted only")
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise ValueError("Pinned tools require Linux x86_64")
    before = snapshot(ROOT)
    directory = Path(
        tempfile.mkdtemp(prefix="security-" + args.scanner + "-", dir=os.environ["RUNNER_TEMP"])
    )
    directory.chmod(0o700)
    config = validate_config(json.loads((ROOT / ".github/security/coverage.json").read_text()))
    # No project install/build/test scripts or containers are started by these scanners.
    result = (
        scan_gitleaks(directory) if args.scanner == "gitleaks" else scan_trivy(directory, config)
    )
    ensure_unchanged(before, ROOT)
    result["checkout_unchanged"] = True
    publish_aggregate(result)
    return 1 if result["blocked"] else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt):
        print(
            "Security scan INCOMPLETE: tool, report, coverage or integrity verification failed. Details remain runner-local."
        )
        raise SystemExit(1) from None
