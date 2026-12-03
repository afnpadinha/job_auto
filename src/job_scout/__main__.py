"""Start the worker: `python -m job_scout`."""

import logging
import os
from pathlib import Path
from threading import Event

import httpx

from job_scout.db.connection import database_url
from job_scout.pipeline.runner import run_forever, stop_on_signals

SOURCES_FILE_VAR = "SOURCES_FILE"
DEFAULT_SOURCES_FILE = "sources.yaml"


def main() -> None:
    """Run the worker until it receives a stop signal."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    stop = Event()
    stop_on_signals(stop)
    sources_file = Path(os.environ.get(SOURCES_FILE_VAR, DEFAULT_SOURCES_FILE))
    with httpx.Client() as client:
        run_forever(database_url(), client, sources_file, stop)


if __name__ == "__main__":
    main()
