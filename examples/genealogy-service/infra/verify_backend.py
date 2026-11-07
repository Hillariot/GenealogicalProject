"""Authenticated real-stack smoke. Requires a running local API/dispatcher/Worker and real models.

No mocks, model downloads, Git writes or Docker mutations. Prints no password/token.
"""

import argparse
import getpass
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile


def run(base_url, login, password, images, output, compare=None, timeout=600):
    parsed = urllib.parse.urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise ValueError("Only an explicit loopback API origin is supported")
    base_url = base_url.rstrip("/")
    token = None
    # Disable inherited HTTP proxies and redirects so credentials cannot leave the chosen local origin.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(method, path, body=None, content_type="application/json", authenticated=True):
        if not path.startswith("/api/v1/") or path.startswith("//"):
            raise ValueError("Unexpected API path")
        headers = {"Content-Type": content_type}
        if authenticated:
            headers["Authorization"] = "Bearer " + token
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base_url + path, data=body, headers=headers, method=method)
        with opener.open(req, timeout=30) as response:
            data = response.read()
            return (
                json.loads(data)
                if response.headers.get_content_type() == "application/json"
                else data
            )

    signed = request(
        "POST", "/api/v1/auth/login", {"login": login, "password": password}, authenticated=False
    )
    token = signed["access_token"]
    try:
        previous = json.loads(Path(compare).read_text(encoding="utf-8")) if compare else None
        if previous:
            document_id = previous["document_id"]
        else:
            if not images:
                raise ValueError("At least one real --image is required")
            document_id = None
            for index, path in enumerate(images, 1):
                raw = Path(path).read_bytes()
                if not 0 < len(raw) <= 33554432:
                    raise ValueError("Image exceeds local smoke limit (32 MiB)")
                boundary = "genealogy_" + secrets.token_hex(16)
                fields = (
                    {"kind": "newspaper", "title": "A-01.6 operator-selected smoke"}
                    if index == 1
                    else {"page_number": str(index)}
                )
                data = bytearray()
                for key, value in fields.items():
                    data.extend(
                        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                    )
                data.extend(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="scan"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
                )
                data.extend(raw)
                data.extend(f"\r\n--{boundary}--\r\n".encode())
                route = (
                    "/api/v1/documents" if index == 1 else f"/api/v1/documents/{document_id}/pages"
                )
                value = request(
                    "POST", route, bytes(data), f"multipart/form-data; boundary={boundary}"
                )
                if index == 1:
                    document_id = value["id"]
            try:
                request("POST", f"/api/v1/documents/{document_id}/process", {"kind": "integration"})
            except urllib.error.HTTPError as exc:
                if exc.code != 409:
                    raise
                # Auto-upload processing may already have created the document job.
            deadline = time.monotonic() + timeout
            while True:
                jobs = request("GET", f"/api/v1/documents/{document_id}/jobs")
                if jobs and all(j["status"] in {"completed", "failed"} for j in jobs):
                    if any(j["status"] != "completed" for j in jobs):
                        raise ValueError(
                            "Real processing failed/partial; inspect authenticated job API"
                        )
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("Real processing did not finish before deadline")
                time.sleep(1)
        document = request("GET", f"/api/v1/documents/{document_id}")
        pages = []
        for index, page in enumerate(document["pages"]):
            raw = request("GET", page["image_url"])
            sha = hashlib.sha256(raw).hexdigest()
            if images:
                assert raw == Path(images[index]).read_bytes(), "Original image changed"
            pages.append({"id": page["id"], "sha256": sha, "size": len(raw)})
        results = request("GET", f"/api/v1/documents/{document_id}/results?limit=100")
        assert results["total"] == len(results["artifacts"]), "Smoke supports at most 100 versions"
        structured = request("GET", f"/api/v1/documents/{document_id}/structured")
        assert (
            structured["pipeline_status"] == "incomplete_module_c"
            and structured["genealogy_status"] == "matching_available"
        )
        assert all(p["status"] == "available" for p in structured["pages"]), (
            "Extraction incomplete/stale"
        )
        versions = sorted(
            [
                {
                    k: a[k]
                    for k in ["id", "kind", "sha256", "page_id", "attempt_id", "parent_version_id"]
                }
                for a in results["artifacts"]
            ],
            key=lambda a: a["id"],
        )
        snapshot = {
            "document_id": document_id,
            "pages": pages,
            "versions": versions,
            "pipeline_status": structured["pipeline_status"],
            "genealogy_status": structured["genealogy_status"],
            "mentions": sum(len(p["mentions"]) for p in structured["pages"]),
            "facts": sum(len(p["facts"]) for p in structured["pages"]),
        }
        if previous:
            assert snapshot == previous, "Persisted IDs, originals or results changed"
        output = Path(output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", encoding="utf-8", dir=output.parent, delete=False) as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
            temporary = Path(f.name)
        temporary.replace(output)
        return snapshot
    finally:
        if token:
            request("POST", "/api/v1/auth/logout")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--login", required=True)
    parser.add_argument("--image", action="append", default=[])
    parser.add_argument("--output", required=True)
    parser.add_argument("--compare")
    args = parser.parse_args()
    try:
        snapshot = run(
            args.base_url,
            args.login,
            getpass.getpass("Password: "),
            args.image,
            args.output,
            args.compare,
        )
    except Exception as exc:
        parser.exit(
            1,
            f"Real-stack verification failed ({type(exc).__name__}); inspect local safe API/job logs\n",
        )
    print(
        json.dumps(
            {
                "document_id": snapshot["document_id"],
                "pages": len(snapshot["pages"]),
                "versions": len(snapshot["versions"]),
                "pipeline_status": snapshot["pipeline_status"],
            }
        )
    )


if __name__ == "__main__":
    main()
