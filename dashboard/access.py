"""Local-demonstration dashboard authorization; no application-user SSO claim."""
import hashlib
import hmac
import re

from flask import Flask, Response, request

ADMIN_USER = "eop-admin"


def install_dashboard_access(server: Flask, token_digest: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", token_digest or ""):
        raise RuntimeError("Configure DASHBOARD_ADMIN_TOKEN_SHA256 before starting dashboard")

    @server.before_request
    def require_dashboard_admin():
        # The only anonymous resource is process liveness; it exposes no database information.
        if request.path == "/healthz" and request.method in {"GET", "HEAD"}:
            return Response("ok\n", mimetype="text/plain")
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            return Response("Forbidden\n", status=403, mimetype="text/plain")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin and origin != request.host_url.rstrip("/"):
                return Response("Forbidden\n", status=403, mimetype="text/plain")
        auth = request.authorization
        if auth and auth.type.lower() == "basic" and auth.username and auth.password:
            candidate = auth.password
            if len(candidate) <= 128 and candidate.isascii():
                supplied = hashlib.sha256(candidate.encode("ascii")).hexdigest()
                user_ok = hmac.compare_digest(auth.username.encode("utf-8"), ADMIN_USER.encode("utf-8"))
                secret_ok = hmac.compare_digest(supplied, token_digest)
                if user_ok and secret_ok:
                    return None
        return Response("Authentication required\n", status=401, mimetype="text/plain",
                        headers={"WWW-Authenticate": 'Basic realm="Election dashboard", charset="UTF-8"'})

    @server.after_request
    def secure_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
