"""Verify the root Compose stack with disposable containers, ports and volumes."""

import argparse
import base64
import json
import os
import re
import socket
import subprocess
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg=="
)
HTTP = build_opener(ProxyHandler({}))


def local_ports():
    with socket.socket() as api, socket.socket() as web:
        api.bind(("127.0.0.1", 0))
        web.bind(("127.0.0.1", 0))
        return api.getsockname()[1], web.getsockname()[1]


def request(base, path, *, status=200, method="GET", token=None, data=None, content_type=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if content_type:
        headers["Content-Type"] = content_type
    with_response = Request(base + path, method=method, data=data, headers=headers)
    try:
        response = HTTP.open(with_response, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        if response.status != status:
            raise RuntimeError(f"{method} {path}: expected HTTP {status}, got {response.status}")
        return response.read()


def login(web, login_name, password):
    response = request(
        web,
        "/api/v1/auth/login",
        method="POST",
        data=json.dumps({"login": login_name, "password": password}).encode(),
        content_type="application/json",
    )
    return json.loads(response)["access_token"]


def upload_private(web, token):
    boundary = uuid4().hex
    data = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="kind"\r\n\r\nnewspaper\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="visibility"\r\n\r\nprivate\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="title"\r\n\r\nCompose verification\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="test.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode()
        + PNG
        + f"\r\n--{boundary}--\r\n".encode()
    )
    return json.loads(
        request(
            web,
            "/api/v1/documents",
            status=201,
            method="POST",
            token=token,
            data=data,
            content_type=f"multipart/form-data; boundary={boundary}",
        )
    )


def verify_services(compose, api, web, *, docs_enabled):
    entries = compose("ps", "--all", "--format", "json").strip()
    # Compose emits newline-delimited objects. Older versions can emit an array.
    rows = (
        json.loads(entries)
        if entries.startswith("[")
        else [json.loads(line) for line in entries.splitlines()]
    )
    services = {row["Service"]: row for row in rows}
    for service in ("api", "web", "worker", "dispatcher", "postgres", "redis"):
        assert services[service]["State"] == "running", service
    assert services["migrate"]["State"] == "exited" and services["migrate"]["ExitCode"] == 0
    assert json.loads(request(api, "/health/ready"))["checks"] == {"postgres": "ok", "redis": "ok"}
    assert json.loads(request(web, "/health/ready"))["status"] == "ok"
    html = request(web, "/").decode()
    script = re.search(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', html)
    assert script and request(web, script[1]), "Vite bundle must be served by Nginx"
    if docs_enabled:
        swagger = request(api, "/docs")
        assert b"SwaggerUIBundle" in swagger and b"/openapi.json" in swagger
        schema = json.loads(request(api, "/openapi.json"))
        assert len(schema["paths"]) > 1
        assert (
            "multipart/form-data"
            in (schema["paths"]["/api/v1/documents"]["post"]["requestBody"]["content"])
        )
    else:
        request(api, "/docs", status=404)
        request(api, "/openapi.json", status=404)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-timeout", type=int, default=1200, metavar="SECONDS")
    args = parser.parse_args()
    if args.build_timeout < 1:
        parser.error("--build-timeout must be positive")
    project = "istoki-check-" + uuid4().hex[:12]
    api_port, web_port = local_ports()
    api, web = (f"http://127.0.0.1:{port}" for port in (api_port, web_port))
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COMPOSE_", "QWEN__"))
        and key
        not in {
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "POSTGRES_PASSWORD",
            "DOCS_ENABLED",
            "OCR_NODE_URL",
            "OCR_NODE_TOKEN",
            "OCR_NODE_ENGINE",
            "PROCESSING_ENABLED",
            "PROCESSING_HANDLER",
            "AUTO_PROCESS_UPLOADS",
            "NLP_EXTRACTION_ENABLED",
            "NLP_MATCHING_ENABLED",
        }
    }
    env.update(API_PORT=str(api_port), WEB_PORT=str(web_port))
    with TemporaryDirectory(prefix="istoki-compose-") as directory:
        env_file = Path(directory) / "empty.env"
        env_file.touch()
        command = [
            "docker",
            "--context",
            "default",
            "compose",
            "--project-name",
            project,
            "--env-file",
            str(env_file),
            "--file",
            str(ROOT / "compose.yaml"),
        ]

        def compose(*args, stdin=None, timeout=180, check=True, capture=True):
            output = subprocess.run(
                [*command, *args],
                cwd=ROOT,
                env=env,
                input=stdin,
                capture_output=capture,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
            )
            if check and output.returncode:
                details = (output.stdout or "") + (output.stderr or "")
                raise RuntimeError(f"Compose {args[0]} failed ({output.returncode})\n{details}")
            return output.stdout

        compose("version")
        compose("config", "--quiet")
        try:
            print(f"Building and starting {project} with empty volumes.", flush=True)
            compose(
                "up",
                "--build",
                "--wait",
                "--wait-timeout",
                "150",
                timeout=args.build_timeout,
                capture=False,
            )
            verify_services(compose, api, web, docs_enabled=True)
            print("The initial stack is ready. Checking REST and access control.", flush=True)
            password = token_urlsafe(24)
            for role in ("researcher", "viewer"):
                compose(
                    "exec",
                    "-T",
                    "api",
                    "python",
                    "-m",
                    "genealogy_api.users",
                    "create",
                    "--login",
                    f"compose-{role}",
                    "--role",
                    role,
                    stdin=f"{password}\n{password}\n",
                )
            owner = login(web, "compose-researcher", password)
            viewer = login(web, "compose-viewer", password)
            doc = upload_private(web, owner)
            path = f"/api/v1/documents/{doc['id']}"
            original = path + f"/pages/{doc['pages'][0]['id']}/original"
            assert request(web, original, token=owner) == PNG
            request(web, path, token=viewer, status=404)
            request(web, original, token=viewer, status=404)
            assert (
                json.loads(request(web, "/api/v1/documents?limit=1&offset=0", token=viewer))[
                    "total"
                ]
                == 0
            )
            request(web, path, method="DELETE", token=viewer, status=403)
            job = json.loads(
                request(
                    web,
                    path + "/process",
                    method="POST",
                    token=owner,
                    status=202,
                    data=b'{"kind":"recognition"}',
                    content_type="application/json",
                )
            )
            assert job["stage"] == "awaiting_handler" and job["processing_enabled"] is False
            compose("exec", "-T", "redis", "redis-cli", "SET", "compose-sentinel", project)
            compose(
                "exec",
                "-T",
                "api",
                "python",
                "-c",
                "from pathlib import Path; Path('/data/results/compose-sentinel').write_text('persistent')",
            )

            compose("down")
            env["DOCS_ENABLED"] = "false"
            print("Starting the same project again with its existing volumes.", flush=True)
            compose("up", "--no-build", "--wait", "--wait-timeout", "150", capture=False)
            verify_services(compose, api, web, docs_enabled=False)
            assert json.loads(request(web, path, token=owner))["id"] == doc["id"]
            assert request(web, original, token=owner) == PNG
            saved_job = json.loads(request(web, f"/api/v1/jobs/{job['id']}", token=owner))
            assert saved_job["id"] == job["id"] and saved_job["stage"] == "awaiting_handler"
            request(web, path, token=viewer, status=404)
            assert (
                compose("exec", "-T", "redis", "redis-cli", "GET", "compose-sentinel").strip()
                == project
            )
            assert (
                compose("exec", "-T", "api", "cat", "/data/results/compose-sentinel").strip()
                == "persistent"
            )
            print("Compose startup, API, Frontend, ACL and persistence checks passed.")
        except Exception:
            print(compose("ps", "--all", check=False))
            print(compose("logs", "--no-color", "--tail", "80", check=False))
            raise
        finally:
            compose("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    main()
