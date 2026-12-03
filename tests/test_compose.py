"""Guards on the worker service in docker-compose.yml. Reads the file only: no Docker needed."""

from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
WORKER = COMPOSE["services"]["worker"]


def test_worker_waits_for_a_healthy_database() -> None:
    assert WORKER["depends_on"]["db"]["condition"] == "service_healthy"


def test_worker_reaches_the_database_inside_docker_not_through_the_host_port() -> None:
    url = WORKER["environment"]["DATABASE_URL"]
    assert "@db:5432/" in url
    assert "localhost" not in url


def test_worker_mounts_sources_yaml_read_only() -> None:
    assert "./sources.yaml:/app/sources.yaml:ro" in WORKER["volumes"]


def test_worker_gets_time_to_finish_a_cycle_when_stopped() -> None:
    assert int(WORKER["stop_grace_period"].removesuffix("s")) >= 60


def test_worker_restarts_unless_stopped() -> None:
    assert WORKER["restart"] == "unless-stopped"


def test_the_image_never_contains_the_env_file() -> None:
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    assert ".env" in ignored
    assert "!.env.example" in ignored


def test_the_image_runs_the_worker_with_python_as_process_one() -> None:
    cmd = [
        line for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("CMD")
    ]
    assert cmd == ['CMD ["/app/.venv/bin/python", "-m", "job_scout"]']  # exec form, gets SIGTERM
