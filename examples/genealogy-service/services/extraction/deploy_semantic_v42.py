"""Manual deployment from an already reviewed local checkout. No Git network or migrations."""

import argparse
import copy
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path("/srv/genealogical")
BACKEND = ("api", "worker", "dispatcher")
ROLES = (*BACKEND, "web")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(*argv, timeout=120, **kwargs):
    output = subprocess.run(
        argv,
        check=True,
        timeout=timeout,
        stderr=subprocess.PIPE,
        stdout=kwargs.pop("stdout", subprocess.PIPE),
        **kwargs,
    )
    return (output.stdout or b"").decode().strip()


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def inspect(role):
    return json.loads(docker("inspect", f"genealogical-{role}-1"))[0]


def ready(roles, ids):
    for role in roles:
        item = inspect(role)
        state = item["State"]
        require(
            item["Image"] == ids[role]
            and state["Running"]
            and state.get("Health", {}).get("Status", "healthy") == "healthy",
            role + " unavailable",
        )
    docker(
        "exec",
        "genealogical-api-1",
        "python",
        "-c",
        "import json,urllib.request as u\n"
        "with u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8000/health/ready',timeout=6) as r:\n"
        " d=json.load(r)\n"
        " if d['status']!='ok' or any(d['checks'][k]!='ok' for k in ('postgres','redis')): raise SystemExit(1)",
    )
    docker("exec", "genealogical-web-1", "nginx", "-t")
    docker("exec", "genealogical-web-1", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/")


def configuration(live):
    labels = live["api"]["Config"]["Labels"]
    prefix = "com.docker.compose.project."
    cmd = ["compose", "-p", "genealogical", "--project-directory", labels[prefix + "working_dir"]]
    require(Path(cmd[-1]).resolve(strict=True).is_relative_to(ROOT), "Unknown Compose directory")
    paths = []
    for flag, key in (("--env-file", "environment_file"), ("-f", "config_files")):
        for name in labels[prefix + key].split(","):
            path = Path(name).resolve(strict=True)
            require(path.is_file() and path.is_relative_to(ROOT), "Unknown Compose file")
            paths.append(path)
            cmd.extend((flag, str(path)))
    return cmd, paths


def render(cmd):
    return json.loads(docker(*cmd, "config", "--format", "json"))


def up(cmd):
    docker(
        *cmd,
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--wait",
        "--wait-timeout",
        "180",
        *ROLES,
        timeout=300,
    )


def atomic_json(path, value):
    temp = path.with_suffix(".tmp")
    with temp.open("x", encoding="utf-8") as out:
        json.dump(value, out, indent=2)
    temp.replace(path)


def backup_files(backup, paths, old):
    atomic_json(backup / "images.json", old)
    with tarfile.open(backup / "compose.tar.gz", "x:gz") as archive:
        for path in paths:
            archive.add(path, arcname=str(path.relative_to(ROOT)), recursive=False)
    with tarfile.open(backup / "compose.tar.gz", "r:gz") as archive:
        for path in paths:
            require(
                archive.extractfile(str(path.relative_to(ROOT))).read() == path.read_bytes(),
                "Backup verification failed",
            )
    # Keep immutable local image IDs reachable even if a mutable tag moves.
    for role, image in old.items():
        docker("image", "tag", image, "genealogical-backup:" + backup.name + "-" + role)


def switch(command, candidate, old, new, check_idle, dump):
    try:
        # Keep new submissions out during the final idle check and snapshot.
        docker(*command, "stop", "-t", "60", "web", "api", "dispatcher", timeout=220)
        check_idle()
        docker(*command, "stop", "-t", "120", "worker", timeout=150)
        check_idle()
        dump()
        up(candidate)
        ready(ROLES, new)
    except BaseException:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        print("DEPLOY_FAILED — reverting application images", file=sys.stderr)
        try:
            # No schema change. Never overwrite user data with the earlier dump.
            up(command)
            ready(ROLES, old)
        except BaseException:
            print("ROLLBACK_FAILED — inspect backup and containers", file=sys.stderr)
            raise
        print("ROLLBACK_OK", file=sys.stderr)
        raise


def deploy(revision, enable):
    checkout = Path(__file__).resolve().parents[4]
    require(
        run("git", "rev-parse", "HEAD", cwd=checkout) == revision,
        "Checkout differs from requested SHA",
    )
    live = {r: inspect(r) for r in (*ROLES, "postgres", "redis")}
    command, paths = configuration(live)
    before = render(command)
    old = {r: live[r]["Image"] for r in ROLES}
    ready(ROLES, old)
    for r in ROLES:
        spec = before["services"][r]
        tag = spec.get("image") or "genealogical-" + r
        require(
            docker("image", "inspect", "--format", "{{.Id}}", tag) == old[r],
            "Unexpected live image",
        )
        env = dict(item.split("=", 1) for item in live[r]["Config"]["Env"])
        require(
            all(
                env.get(k) == str(v)
                for k, v in spec.get("environment", {}).items()
                if v is not None
            ),
            "Environment drift",
        )
    pg = dict(item.split("=", 1) for item in live["postgres"]["Config"]["Env"])
    database = pg.get("POSTGRES_DB", "genealogy")
    user = pg["POSTGRES_USER"]
    require(database == "genealogy" and re.fullmatch(r"[a-zA-Z_]\w*", user), "Unexpected database")
    schema = before["services"]["api"]["environment"].get("POSTGRES_SCHEMA") or "public"
    require(re.fullmatch(r"[a-z_]\w*", schema), "Unexpected schema")

    def check_idle():
        count = docker(
            "exec",
            "genealogical-postgres-1",
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            user,
            "-d",
            database,
            "-c",
            f"""SELECT count(*) FROM "{schema}".processing_jobs WHERE status IN ('queued','running')""",
            timeout=20,
        )
        require(count == "0", "Pending jobs")

    check_idle()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + revision[:12]
    tags = {
        r: "genealogical-release:" + stamp + "-" + ("api" if r == "dispatcher" else r)
        for r in ROLES
    }
    # Build strictly from committed paths. Local state and private files stay off the build context.
    with TemporaryDirectory(dir=ROOT) as td:
        archive = Path(td) / "source.tar"
        run(
            "git",
            "archive",
            "--format=tar",
            "-o",
            archive,
            revision,
            "examples/genealogy-service",
            cwd=checkout,
        )
        with tarfile.open(archive) as source:
            require(all(m.isfile() or m.isdir() for m in source), "Unexpected release file type")
            source.extractall(td, filter="data")
        base = Path(td) / "examples/genealogy-service"
        for role, ocr in (("api", "none"), ("worker", "rapidocr")):
            docker(
                "build",
                "--target",
                "backend",
                "--build-arg",
                "OCR_COMPONENTS=" + ocr,
                "--label",
                "org.opencontainers.image.revision=" + revision,
                "-f",
                "apps/api/Dockerfile",
                "-t",
                tags[role],
                ".",
                cwd=base,
                timeout=2400,
            )
            docker("run", "--rm", "--network", "none", tags[role], "python", "-m", "pip", "check")
            docker(
                "run",
                "--rm",
                "--network",
                "none",
                tags[role],
                "python",
                "-c",
                "from genealogy_extraction.semantic_v42 import Discovery; from genealogy_api.pipeline import process; Discovery.model_json_schema()",
            )
        docker(
            "build",
            "--label",
            "org.opencontainers.image.revision=" + revision,
            "-t",
            tags["web"],
            ".",
            cwd=base / "apps/web",
            timeout=1800,
        )
    new = {r: docker("image", "inspect", "--format", "{{.Id}}", tags[r]) for r in ROLES}
    overlay = ROOT / "deploy" / ("semantic-42-" + stamp + ".json")
    changes = {r: {"image": tags[r]} for r in ROLES}
    expected = copy.deepcopy(before)
    for r in ROLES:
        expected["services"][r]["image"] = tags[r]
        if enable and r in BACKEND:
            changes[r]["environment"] = {"QWEN__SEMANTIC_VERSION": "4.2"}
            expected["services"][r]["environment"].update(changes[r]["environment"])
    atomic_json(overlay, {"services": changes})
    candidate = command + ["-f", str(overlay)]
    require(
        render(command) == before and render(candidate) == expected, "Unexpected Compose changes"
    )
    require(all(inspect(r)["Id"] == live[r]["Id"] for r in live), "Deployment changed")
    backup = ROOT / "backups" / stamp
    backup.mkdir(mode=0o700, parents=True)
    print("BACKUP", backup, flush=True)
    backup_files(backup, paths, old)
    atomic_json(
        backup / "release.json", dict(revision=revision, previous=command, candidate=candidate)
    )

    def dump():
        archive = backup / "genealogy.dump"
        with archive.open("xb") as out:
            docker(
                "exec",
                "genealogical-postgres-1",
                "pg_dump",
                "-Fc",
                "-U",
                user,
                "-d",
                database,
                stdout=out,
                timeout=1200,
            )
        require(archive.stat().st_size > 0, "Empty backup")
        with archive.open("rb") as stream:
            docker(
                "exec",
                "-i",
                "genealogical-postgres-1",
                "pg_restore",
                "-f",
                "-",
                stdin=stream,
                stdout=subprocess.DEVNULL,
                timeout=1200,
            )
        require(render(command) == before and render(candidate) == expected, "Compose changed")

    def interrupted(*args):
        raise InterruptedError()

    check_idle()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    switch(command, candidate, old, new, check_idle, dump)
    print("DEPLOY_OK", revision, overlay)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", required=True, metavar="FULL_SHA")
    parser.add_argument("--enable-42", action="store_true", help="opt in after isolated acceptance")
    args = parser.parse_args()
    require(
        re.fullmatch("[0-9a-f]{40}", args.apply) and sys.platform == "linux",
        "Linux and full SHA required",
    )
    import fcntl

    os.umask(0o077)
    with (ROOT / ".semantic-deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deploy(args.apply, args.enable_42)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Do not expose Compose, SQL or local environment contents.
        print("Deployment stopped", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
