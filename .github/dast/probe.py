"""Read-only readiness checks against the fixed disposable fixture, not a URL input."""
import json
import urllib.error
import urllib.request

TARGET = "http://web"
EXPECTED = {"/": 200, "/login": 200, "/api/health": 200,
            "/api/auth/login-context": 200, "/api/auth/me": 401}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for path, status in EXPECTED.items():
        try:
            response = client.open(urllib.request.Request(TARGET + path,
                                   headers={"Accept": "application/json"} if path.startswith("/api/") else {}), timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            body = response.read(2_000_000).decode("utf-8")
            if response.code != status:
                raise ValueError("Fixture response status does not match the anonymous pilot contract")
            if path in ("/", "/login") and "FamilyHub" not in body:
                raise ValueError("Fixture did not serve the actual FamilyHub frontend")
            if path == "/api/health" and json.loads(body) != {"status": "ok", "service": "familyhub-api"}:
                raise ValueError("Fixture did not serve the actual FamilyHub API")
    print("Disposable FamilyHub readiness: 5 expected anonymous responses verified.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Never print an HTTP body, login-context token, URL, or raw exception.
        raise SystemExit("Disposable fixture readiness failed; no scan was accepted.") from None
