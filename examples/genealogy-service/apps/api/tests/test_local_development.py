"""Offline checks of the actual app factory and root development configuration."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from genealogy_api.config import Settings
from genealogy_api.main import create_app
from pydantic import ValidationError
from test_app import offline as offline

ROOT = Path(__file__).resolve().parents[5]
COMPOSE = ROOT / "compose.yaml"


@pytest.fixture
def compose():
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def configured(tmp_path, **overrides):
    return Settings(
        _env_file=None,
        postgres_password="local-test-only",
        file_storage_root=tmp_path / "originals",
        result_storage_root=tmp_path / "results",
        **overrides,
    )


@pytest.mark.parametrize("enabled", [True, False])
def test_documentation_switch_preserves_authenticated_api(tmp_path, enabled):
    app = create_app(configured(tmp_path, docs_enabled=enabled))
    with TestClient(app) as client:
        docs = client.get("/docs")
        response = client.get("/openapi.json")
        assert docs.status_code == response.status_code == (200 if enabled else 404)
        if enabled:
            assert "swagger-ui" in docs.text
            assert "/openapi.json" in docs.text
            assert response.json() == app.openapi()
        for path in ("/redoc", "/docs/oauth2-redirect"):
            assert client.get(path).status_code == 404
        assert client.get("/health/live").status_code == 200
        assert client.get("/api/v1/documents").status_code == 401


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_factory_reads_documentation_environment(monkeypatch, tmp_path, enabled):
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-test-only")
    monkeypatch.setenv("DOCS_ENABLED", enabled)
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(tmp_path / "originals"))
    monkeypatch.setenv("RESULT_STORAGE_ROOT", str(tmp_path / "results"))
    app = create_app()
    assert app.docs_url == ("/docs" if enabled == "true" else None)
    assert app.openapi_url == ("/openapi.json" if enabled == "true" else None)


def test_documentation_default_is_private_and_boolean_is_validated(monkeypatch, tmp_path):
    monkeypatch.delenv("DOCS_ENABLED", raising=False)
    assert configured(tmp_path).docs_enabled is False
    with pytest.raises(ValidationError):
        configured(tmp_path, docs_enabled="sometimes")


def test_openapi_is_generated_from_live_routes_with_resolvable_schemas(tmp_path):
    app = create_app(configured(tmp_path, docs_enabled=True))

    @app.get("/schema-regression", include_in_schema=True)
    async def regression(value: int) -> dict[str, int]:
        """A route added before generation must appear without updating a schema file."""
        return {"value": value}

    schema = app.openapi()
    assert schema["openapi"].startswith("3.1.")
    assert schema["info"]["description"]
    assert "/schema-regression" in schema["paths"]
    paths = schema["paths"]
    for path, method in (
        ("/api/v1/auth/login", "post"),
        ("/api/v1/documents", "get"),
        ("/api/v1/documents", "post"),
        ("/api/v1/documents/{document_id}/process", "post"),
        ("/api/v1/jobs/{job_id}", "get"),
    ):
        assert paths[path][method]["summary"]
        assert paths[path][method]["description"]
    parameters = {p["name"]: p for p in paths["/api/v1/documents"]["get"]["parameters"]}
    assert parameters["limit"]["schema"]["minimum"] == 1
    assert parameters["limit"]["schema"]["maximum"] == 100
    assert parameters["offset"]["in"] == "query"
    process = paths["/api/v1/documents/{document_id}/process"]["post"]
    assert process["parameters"][0]["required"]
    assert process["requestBody"]["content"]["application/json"]
    login = paths["/api/v1/auth/login"]["post"]["requestBody"]["content"]["application/json"]
    assert login["schema"]["$ref"].endswith("/LoginRequest")
    assert schema["components"]["schemas"]["LoginRequest"]["properties"]["password"]["writeOnly"]
    upload = paths["/api/v1/documents"]["post"]["requestBody"]["content"]["multipart/form-data"][
        "schema"
    ]
    assert {"file", "kind"} <= set(upload["required"])
    assert upload["properties"]["file"] == {"type": "string", "format": "binary"}
    assert paths["/api/v1/documents"]["get"]["security"] == [{"HTTPBearer": []}]
    assert schema["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    operation_ids = [
        operation["operationId"]
        for path in paths.values()
        for operation in path.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]
    assert len(operation_ids) == len(set(operation_ids))

    def check_references(value):
        if isinstance(value, dict):
            if "$ref" in value:
                reference = value["$ref"]
                assert reference.startswith("#/"), reference
                target = schema
                for part in reference[2:].split("/"):
                    target = target[part.replace("~1", "/").replace("~0", "~")]
            for child in value.values():
                check_references(child)
        elif isinstance(value, list):
            for child in value:
                check_references(child)

    check_references(schema)


def test_compose_gates_application_on_migrations_and_dependency_health(compose):
    services = compose["services"]
    assert {"web", "api", "postgres", "redis", "worker", "dispatcher", "migrate"} == set(services)
    migration = services["migrate"]
    assert migration["command"] == [
        "python",
        "-m",
        "alembic",
        "-c",
        "/app/alembic.ini",
        "upgrade",
        "head",
    ]
    assert migration["restart"] == "no"
    assert migration["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    for service in ("api", "worker", "dispatcher"):
        dependencies = services[service]["depends_on"]
        assert dependencies["migrate"]["condition"] == "service_completed_successfully"
        assert dependencies["postgres"]["condition"] == "service_healthy"
        assert dependencies["redis"]["condition"] == "service_healthy"
    assert services["web"]["depends_on"]["api"]["condition"] == "service_healthy"
    assert services["worker"]["command"] == ["python", "-m", "genealogy_api.worker"]
    assert services["dispatcher"]["command"] == ["python", "-m", "genealogy_api.dispatcher"]
    for name in ("postgres", "redis", "api", "web"):
        assert services[name]["healthcheck"]["test"]

    # An accidental dependency cycle would prevent the one-command startup.
    def visit(name, ancestors=()):
        assert name not in ancestors, ancestors + (name,)
        for dependency in services[name].get("depends_on", {}):
            visit(dependency, ancestors + (name,))

    for name in services:
        visit(name)


def test_compose_uses_existing_images_and_persistent_isolated_storage(compose):
    services = compose["services"]
    for name, service in services.items():
        assert not service.get("profiles"), name
        assert "privileged" not in service and "gpus" not in service
        if "build" in service:
            build = service["build"]
            context = (ROOT / build["context"]).resolve()
            assert context.is_relative_to(ROOT)
            assert (context / build.get("dockerfile", "Dockerfile")).is_file()
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:"), name
        for mount in service.get("volumes", []):
            assert mount.split(":")[0] in compose["volumes"], (name, mount)
    assert "ports" not in services["postgres"] and "ports" not in services["redis"]
    assert "postgres_data:/var/lib/postgresql/data" in services["postgres"]["volumes"]
    assert "redis_data:/data" in services["redis"]["volumes"]
    for name in ("api", "worker", "dispatcher"):
        assert "results_data:/data/results" in services[name]["volumes"]
        assert any(
            mount.startswith("files_data:/data/files") for mount in services[name]["volumes"]
        )
        assert services[name]["build"]["args"]["OCR_COMPONENTS"] == "none"
    assert (
        services["api"]["environment"]["POSTGRES_PASSWORD"]
        == services["postgres"]["environment"]["POSTGRES_PASSWORD"]
    )
    assert not any(
        "/docker-entrypoint-initdb.d" in mount for mount in services["postgres"]["volumes"]
    )


def test_local_configuration_needs_no_models_or_external_services(compose, monkeypatch):
    environment = compose["services"]["api"]["environment"]
    # Resolve the few local ${NAME:-default} substitutions without requiring Docker.
    for key, value in environment.items():
        value = str(value)
        if value.startswith("${"):
            value = value.removeprefix("${").removesuffix("}").split(":-", 1)[1]
        monkeypatch.setenv(key, value)
    settings = Settings(_env_file=None)
    assert settings.docs_enabled
    assert not settings.auth_cookie_secure
    assert not settings.processing_enabled and not settings.auto_process_uploads
    assert not settings.auto_relationship_inference
    assert not settings.nlp_extraction_enabled and not settings.nlp_matching_enabled
    assert not settings.openlist_enabled
    assert settings.processing_handler is None and settings.ocr_node_url is None
    assert settings.ocr_catalog_path is settings.ocr_weights_root is settings.ocr_profile is None


def test_docker_compose_config_with_empty_environment_file(tmp_path):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI is unavailable; static Compose checks still run")
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"POSTGRES_PASSWORD", "DOCS_ENABLED", "WEB_PORT", "API_PORT"}
        and not key.startswith("COMPOSE_")
    }
    result = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            str(empty),
            "-f",
            str(COMPOSE),
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        shell=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert services["api"]["environment"]["DOCS_ENABLED"] == "true"
    assert services["api"]["environment"]["POSTGRES_PASSWORD"] == "istoki-local-only"
    assert services["postgres"]["environment"]["POSTGRES_PASSWORD"] == "istoki-local-only"


def test_release_compose_keeps_public_documentation_disabled():
    infra = ROOT / "examples/genealogy-service/infra"
    base = yaml.safe_load((infra / "compose.yaml").read_text(encoding="utf-8"))
    release = yaml.safe_load((infra / "compose.deploy.yaml").read_text(encoding="utf-8"))
    for name in ("api", "worker", "dispatcher"):
        assert base["services"][name]["environment"]["DOCS_ENABLED"] == "${DOCS_ENABLED:-false}"
        assert release["services"][name]["environment"]["DOCS_ENABLED"] == "false"
        assert release["services"][name]["environment"]["AUTH_COOKIE_SECURE"] == "true"
