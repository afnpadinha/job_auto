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


# ---- the test service ------------------------------------------------------------------------

TEST = COMPOSE["services"]["test"]
DOCKERFILE_LINES = (ROOT / "Dockerfile").read_text().splitlines()
STAGES = [line for line in DOCKERFILE_LINES if line.startswith("FROM ")]


def test_the_test_service_is_not_started_by_a_plain_up() -> None:
    assert TEST["profiles"] == ["test"]


def test_the_test_service_uses_the_test_stage_of_the_dockerfile() -> None:
    assert TEST["build"]["target"] == "test"
    assert any(line.endswith(" AS test") for line in STAGES)


def test_the_worker_image_is_still_the_last_stage_so_it_stays_the_default() -> None:
    assert STAGES[-1].endswith(" AS worker")


def test_the_test_service_only_ever_touches_the_test_database_inside_docker() -> None:
    url = TEST["environment"]["TEST_DATABASE_URL"]
    assert "@db:5432/" in url
    assert url.endswith("_test")  # the test setup wipes its database
    assert "localhost" not in url


def test_the_test_service_waits_for_a_healthy_database() -> None:
    assert TEST["depends_on"]["db"]["condition"] == "service_healthy"


def test_the_test_service_gets_no_secrets() -> None:
    assert "env_file" not in TEST


def test_the_test_service_mounts_every_file_the_tests_read_read_only() -> None:
    mounted = {volume.split(":")[0].removeprefix("./") for volume in TEST["volumes"]}
    needed = {"tests", "db", "sources.yaml", "docker-compose.yml", "Dockerfile", ".dockerignore"}
    assert needed <= mounted
    assert all(volume.endswith(":ro") for volume in TEST["volumes"])


def test_the_test_service_passes_extra_arguments_to_pytest() -> None:
    # Arguments after `docker compose run --rm test` replace `command`, but are appended to
    # `entrypoint`, so pytest must be the entrypoint and `command` must stay unset.
    assert TEST["entrypoint"][:3] == ["/app/.venv/bin/python", "-m", "pytest"]
    assert "command" not in TEST
