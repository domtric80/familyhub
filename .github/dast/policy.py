"""Fail-closed evaluation; public output contains aggregates, never findings or tokens."""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

TARGET = "http://web"
REQUIRED_PATHS = ("/", "/login", "/api/health", "/api/auth/login-context", "/api/auth/me")
EXPECTED_STATUS = {path: 401 if path == "/api/auth/me" else 200 for path in REQUIRED_PATHS}
RISKS = ("Informational", "Low", "Medium", "High")
EVALUATION_FAILURES = {
    "Scanner failed or did not complete": "scanner_exit",
    "Missing completed coverage proof": "coverage_proof",
    "Active scan or incomplete passive queue": "scan_queue",
    "Missing or out-of-scope visited URLs": "visited_urls",
    "Missing HTTP response coverage": "http_history",
    "Invalid HTTP response coverage": "http_url",
    "Disallowed HTTP method or missing status": "http_method_status",
    "Required application routes were not scanned successfully": "required_routes",
    "Compiled frontend assets were not scanned": "compiled_assets",
    "Invalid ZAP report": "report_format",
    "Invalid ZAP site collection": "report_sites",
    "Out-of-scope report site": "report_scope",
    "Invalid alert collection": "report_alerts",
    "Invalid alert risk": "report_risk",
}


def allowed_origin(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "http" and parsed.hostname == "web" and parsed.port in (None, 80)
                and parsed.username is None and parsed.password is None and not parsed.fragment)
    except ValueError:
        return False


def allowed_url(value):
    if not allowed_origin(value):
        return False
    path = urlsplit(value).path or "/"
    return bool(path in REQUIRED_PATHS or path in ("/robots.txt", "/sitemap.xml")
                or (path.startswith("/assets/") and re.fullmatch(r"/assets/[A-Za-z0-9_./-]+", path)
                    and not any(part in (".", "..") for part in path.split("/"))))


def evaluate(report, coverage, exit_code):
    if type(exit_code) is not int or exit_code not in (0, 2):
        raise ValueError("Scanner failed or did not complete")
    if not isinstance(coverage, dict) or coverage.get("target") != TARGET or coverage.get("completed") is not True:
        raise ValueError("Missing completed coverage proof")
    if any(type(coverage.get(key)) is not int or coverage[key] != 0
           for key in ("active_scans", "passive_remaining")):
        raise ValueError("Active scan or incomplete passive queue")
    urls, responses = coverage.get("urls"), coverage.get("responses")
    if not isinstance(urls, list) or not urls or not all(allowed_url(url) for url in urls):
        raise ValueError("Missing or out-of-scope visited URLs")
    if not isinstance(responses, list) or not responses:
        raise ValueError("Missing HTTP response coverage")
    seen, assets = set(), set()
    for response in responses:
        if not isinstance(response, dict) or not allowed_url(response.get("url")):
            raise ValueError("Invalid HTTP response coverage")
        if response.get("method") not in ("GET", "HEAD") or type(response.get("status")) is not int:
            raise ValueError("Disallowed HTTP method or missing status")
        path = urlsplit(response["url"]).path or "/"
        if response["method"] == "GET" and path in EXPECTED_STATUS:
            if response["status"] != EXPECTED_STATUS[path]:
                raise ValueError("Required application routes were not scanned successfully")
            seen.add(path)
        if response["method"] == "GET" and response["status"] == 200 and path.startswith("/assets/"):
            assets.add(Path(path).suffix)
    if seen != set(REQUIRED_PATHS):
        raise ValueError("Required application routes were not scanned successfully")
    if (not {".js", ".css"}.issubset(assets)
            or not any(urlsplit(url).path.endswith(".js") for url in urls)
            or not any(urlsplit(url).path.endswith(".css") for url in urls)):
        raise ValueError("Compiled frontend assets were not scanned")
    if not isinstance(report, dict) or not isinstance(report.get("@version"), str) or not report["@version"]:
        raise ValueError("Invalid ZAP report")
    sites = report.get("site")
    if not isinstance(sites, list):
        raise ValueError("Invalid ZAP site collection")
    counts = dict.fromkeys(RISKS, 0)
    for site in sites:
        if not isinstance(site, dict) or not allowed_url(site.get("@name", "") + "/"):
            raise ValueError("Out-of-scope report site")
        alerts = site.get("alerts")
        if not isinstance(alerts, list):
            raise ValueError("Invalid alert collection")
        for alert in alerts:
            if not isinstance(alert, dict) or str(alert.get("riskcode")) not in ("0", "1", "2", "3"):
                raise ValueError("Invalid alert risk")
            counts[RISKS[int(alert["riskcode"])]] += 1
    return {"counts": counts, "url_count": len(set(urls)), "required_routes": len(seen), "blocked": counts["High"] > 0}


def validate_compose(config, project, workspace, output):
    if not re.fullmatch(r"fh-zap-[0-9]+-[0-9]+", project):
        raise ValueError("Invalid disposable project name")
    services = config.get("services", {})
    if set(services) != {"dependencies", "postgres", "app", "frontend", "web", "zap"}:
        raise ValueError("Unexpected fixture services")
    if set(config.get("networks", {})) != {"scan", "dependencies"} or config["networks"]["scan"].get("internal") is not True:
        raise ValueError("Runtime network must be internal")
    for name, network in config["networks"].items():
        if network.get("external") or network.get("name") != project + "_" + name:
            raise ValueError("External/shared networks forbidden")
    workspace, output = Path(workspace).resolve(), Path(output).resolve()
    allowed_binds = {
        "dependencies": {"/var/www/html": (workspace / "backend", True)},
        "app": {"/var/www/html": (workspace / "backend", True),
                "/dast/start-app.sh": (workspace / ".github/dast/start-app.sh", True)},
        "web": {"/etc/nginx/conf.d/default.conf": (workspace / "infra/nginx/default.conf", True)},
        "zap": {"/zap/config": (workspace / ".github/dast", True), "/zap/wrk": (output, False)},
        "frontend": {}, "postgres": {},
    }
    for name, service in services.items():
        if (service.get("ports") or service.get("privileged") or service.get("network_mode")
                or service.get("devices") or service.get("env_file") or service.get("secrets")):
            raise ValueError("External access or privileges forbidden")
        if set(service.get("networks", {})) != ({"dependencies"} if name == "dependencies" else {"scan"}):
            raise ValueError("Runtime egress or dependency-network overlap")
        for mount in service.get("volumes", []):
            if "docker.sock" in str(mount) or mount.get("type") not in ("bind", "volume"):
                raise ValueError("Host sockets or unexpected mounts forbidden")
            if mount.get("type") == "volume" and mount.get("source") != "vendor":
                raise ValueError("Unexpected persistent volume")
            if mount.get("type") == "bind":
                expected_bind = allowed_binds[name].get(mount.get("target"))
                if (expected_bind is None or Path(mount["source"]).resolve() != expected_bind[0]
                        or bool(mount.get("read_only", False)) != expected_bind[1]):
                    raise ValueError("Only the declared fixture sources and temporary report directory may be mounted")
    for name, volume in config.get("volumes", {}).items():
        if name != "vendor" or volume.get("external") or volume.get("name") != project + "_vendor":
            raise ValueError("Shared volumes forbidden")
    app = services["app"].get("environment", {})
    expected = {"DB_HOST": "postgres", "DB_DATABASE": "familyhub_dast", "APP_ENV": "production",
                "APP_DEBUG": "false", "MAIL_MAILER": "array", "QUEUE_CONNECTION": "sync"}
    if any(app.get(key) != value for key, value in expected.items()):
        raise ValueError("Only the disposable database and inert integrations are allowed")


def summary_path(directory):
    # Outside the ZAP-writable bind mount: only the host evaluator can publish it.
    return directory.with_name(directory.name + "-summary.json")


def coverage_diagnostics(directory):
    """Fixed route positions and HTTP status numbers, never URLs or HTTP data."""
    try:
        value = json.loads((directory / "coverage.json").read_text())
        responses = value.get("responses", [])
        if not isinstance(responses, list):
            return {}
        statuses = [set() for _ in REQUIRED_PATHS]
        for row in responses:
            if not isinstance(row, dict) or row.get("method") != "GET" or not allowed_url(row.get("url")):
                continue
            path = urlsplit(row["url"]).path or "/"
            status = row.get("status")
            if path in REQUIRED_PATHS and type(status) is int and 100 <= status <= 599:
                statuses[REQUIRED_PATHS.index(path)].add(status)
        return {"required_route_statuses": [sorted(group) for group in statuses]}
    except (ValueError, KeyError, TypeError, OSError, AttributeError):
        return {}


def safe_diagnostics(directory, exit_code):
    """Only fixed categories and numeric source lines; never echo a log line."""
    log_path = directory.with_name(directory.name + "-zap.log")
    text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    categories = {
        "permission_denied": r"(?i)permission denied|read-only file system",
        "missing_file": r"(?i)no such file|not found|does not exist",
        "cli_options": r"(?i)not recognized|unrecognized argument|invalid option|usage:",
        "python_import": r"ModuleNotFoundError|ImportError",
        "python_exception": r"Traceback|AttributeError|TypeError|NameError|ValueError",
        "context_import": r"(?i)failed to load context|could not find custom hooks",
        "zap_startup": r"(?i)failed to start zap|unable to start zap",
        "tool_error": r"(?i)error|exception",
    }
    frames = re.findall(r'File "[^"\n]*/(hooks\.py|policy\.py|zap-baseline\.py|zap_common\.py)", line ([0-9]+)', text)
    return {"scanner_exit": exit_code, "report_present": (directory / "report.json").exists(),
            "coverage_present": (directory / "coverage.json").exists(),
            "categories": [name for name, pattern in categories.items() if re.search(pattern, text)],
            "scope_rejections": re.findall(r"FAMILYHUB_SCOPE_REJECTED=(method|origin|declared_static|parent_node|asset_path|api_path|metadata_path|static_path|nested_path|root_path)\b", text),
            "integration_frames": [f"{name}:{int(line)}" for name, line in frames]}


def write_summary(directory):
    result_path = summary_path(directory)
    result = json.loads(result_path.read_text()) if result_path.exists() else None
    text = "## ZAP anonymous passive pilot\n\n"
    text += "Disposable HTTP fixture only. No authenticated/RBAC, TLS, WAF or production coverage.\n\n"
    if result is None:
        text += "**INCOMPLETE**: fixture or scanner failed; this is not a clean scan.\n"
    else:
        text += "High: {High}; Medium: {Medium}; Low: {Low}; Informational: {Informational}.\n\n".format(**result["counts"])
        text += f"Visited URLs: {int(result['url_count'])}; required routes: {int(result['required_routes'])}/5.\n\n"
        text += "**BLOCKED**: High-risk findings require private investigation.\n" if result["blocked"] else "**COMPLETED**: no High-risk passive finding in this limited scope. Lower-risk findings still require triage.\n"
    text += "\nDetailed logs/reports are not uploaded or posted publicly.\n"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(text)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evaluate", type=int)
    parser.add_argument("--check-compose", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    directory = Path(os.environ.get("DAST_OUTPUT_DIR", "/nonexistent-familyhub-zap"))
    if args.check_compose:
        validate_compose(json.load(sys.stdin), os.environ["COMPOSE_PROJECT_NAME"],
                         os.environ["GITHUB_WORKSPACE"], directory)
        print("Disposable Compose isolation policy verified.")
    elif args.summary:
        write_summary(directory)
    else:
        try:
            result = evaluate(json.loads((directory / "report.json").read_text()),
                              json.loads((directory / "coverage.json").read_text()), args.evaluate)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            diagnostic = safe_diagnostics(directory, args.evaluate)
            diagnostic["policy_failure"] = EVALUATION_FAILURES.get(str(exc), "invalid_data")
            diagnostic.update(coverage_diagnostics(directory))
            print("Sanitized integration diagnostics: " + json.dumps(diagnostic))
            raise
        summary_path(directory).write_text(json.dumps(result), encoding="utf-8")
        print("ZAP completed; aggregate results are in the job summary. Full reports are not public.")
        print("Sanitized ZAP aggregate: " + json.dumps(result))
        return 1 if result["blocked"] else 0
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError):
        # Do not echo scanner-controlled strings, HTTP data, or raw exceptions.
        raise SystemExit("ZAP pilot incomplete or invalid: fail-closed safety check rejected the run.") from None
