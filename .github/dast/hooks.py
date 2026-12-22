"""Official baseline-script hooks: GET-only seeds and independent coverage proof."""
import json
import sys
from pathlib import Path
from urllib.parse import urljoin

# The official baseline loader executes a bare ModuleType without __file__.
# Its fixed readonly configuration mount is the fallback, not a URL/user input.
sys.path.insert(0, str(Path(globals().get("__file__", "/zap/config/hooks.py")).parent))
from policy import REQUIRED_PATHS, TARGET, allowed_origin, allowed_url

OUTPUT = Path("/zap/wrk")


def zap_started(zap, target):
    if target != TARGET + "/":
        raise ValueError("Only the fixed disposable target is permitted")


def zap_tuned(zap):
    zap.spider.set_option_post_form(False)
    zap.spider.set_option_process_form(False)
    # Match the JSON API client contract without altering any server response.
    # A default text/html Accept can trigger Laravel's web-login redirect path.
    result = zap.replacer.add_rule(description="familyhub-dast-json-api", enabled=True,
        matchtype="REQ_HEADER", matchregex=False, matchstring="Accept", replacement="application/json",
        initiators="", method="GET",
        url=r"^http://web(?::80)?/api/(?:health|auth/(?:login-context|me))(?:\?[^#]*)?$")
    if result != "OK":
        raise ValueError("Could not apply the fixed JSON API request contract")


def zap_access_target(zap, target):
    # This hook runs after the official script imports the restricted context.
    if target != TARGET + "/":
        raise ValueError("Only the fixed disposable target is permitted")
    for path in REQUIRED_PATHS:
        zap.core.access_url(TARGET + path, followredirects=False)


def zap_pre_shutdown(zap):
    urls = zap.core.urls()
    # The Sites Tree contains synthetic parent nodes (e.g. /api/auth).
    # They are not evidence of an HTTP request; still reject foreign origins.
    if not isinstance(urls, list) or not all(allowed_origin(url) for url in urls):
        raise ValueError("Scanner observed an out-of-scope URL")
    records = []
    for start in range(0, 5000, 500):
        # Do not filter by target: any actual foreign request must be rejected.
        messages = zap.core.messages(start=start, count=500)
        for message in messages:
            # CoreAPI includes TYPE_TEMPORARY=0 Sites Tree placeholders too.
            # SiteMap.createReference clones a request but never sends it; its
            # timestamp is zero. Never accept these as HTTP coverage.
            history_type = str(message.get("type", ""))
            timestamp = int(message.get("timestamp", -1))
            if history_type == "0" and timestamp == 0:
                continue
            # TYPE_PROXIED=1, TYPE_SPIDER=2, TYPE_ZAP_USER=15 are real requests.
            # Unknown/active/fuzzing/pending-task records are not a passive pass.
            if history_type not in ("1", "2", "15") or timestamp <= 0:
                raise ValueError("Unexpected or incomplete HTTP history record")
            method, url, _ = message["requestHeader"].splitlines()[0].split(" ", 2)
            url = urljoin(TARGET + "/", url)
            status = int(message["responseHeader"].splitlines()[0].split()[1])
            if method not in ("GET", "HEAD") or not allowed_url(url):
                # Fixed classifications only: never disclose a URL, response or token.
                from urllib.parse import urlsplit
                path = urlsplit(url).path
                reason = ("method" if method not in ("GET", "HEAD") else
                          "origin" if not allowed_origin(url) else
                          "declared_static" if path in ("/favicon.svg", "/favicon.ico", "/fonts.css", "/cuba.css") else
                          "parent_node" if path in ("/api", "/api/auth", "/assets") else
                          "asset_path" if path.startswith("/assets/") else
                          "api_path" if path.startswith("/api/") else
                          "metadata_path" if path.startswith("/.") else
                          "static_path" if path.startswith(("/fonts/", "/images/")) else
                          "nested_path" if "/" in path.strip("/") else "root_path")
                print("FAMILYHUB_SCOPE_REJECTED=" + reason)
                raise ValueError("Scanner sent a disallowed method or URL")
            records.append({"url": url, "method": method, "status": status})
        if len(messages) < 500:
            break
    else:
        raise ValueError("Unexpectedly large scan history")
    proof = {"target": TARGET, "completed": True, "urls": sorted({row["url"] for row in records}), "responses": records,
             "active_scans": len(zap.ascan.scans), "passive_remaining": int(zap.pscan.records_to_scan)}
    (OUTPUT / "coverage.json").write_text(json.dumps(proof), encoding="utf-8")
