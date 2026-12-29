"""Entrypoint for the standalone enrichment worker process.

This script is the dedicated entrypoint for the continuous enrichment worker,
the AI annotation worker and, when switched on, the event group worker.  It
initialises the database (creates DBs, indexes, design docs, default user),
starts the daily cleanup and then the long-running CouchDB changes-feed
listeners.

Usage:
    python run_worker.py

In Kubernetes this is run as a single-replica Deployment so that only one
enrichment worker processes the changes feed at any time.
In Docker Compose it is run as a separate ``worker`` service.
"""

import logging
import signal
import sys

from scripts import backfill_sections
from tasks import init
from tasks.enrichment_worker import worker
from tasks.annotation_worker import annotation_worker
from tasks.event_worker import event_group_worker
from api.llm.aisa import log_llm_startup_config
from version import get_version_string

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    stream=sys.stdout,
)

logger = logging.getLogger(__name__)


def _handle_signal(signum: int, _frame: object) -> None:
    """Gracefully stop the workers on SIGTERM/SIGINT."""
    logger.info(f"Received signal {signum}, shutting down workers...")
    worker.running = False
    annotation_worker.running = False
    event_group_worker.running = False
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info(f"{get_version_string()} starting...")
    log_llm_startup_config(logger)
    logger.info("Initialising database...")
    init.run()
    logger.info("Database initialised. Starting workers...")

    # The one place the cleanup runs (#545): daily, the first time now.
    init.start_cleanup()

    worker.start()
    logger.info("Enrichment worker started.")

    annotation_worker.start()
    logger.info("Annotation worker started.")

    # Ends at once unless EVENT_EMBEDDING_ENABLED is true (#378).
    event_group_worker.start()

    # Give pre-#266 articles (and those whose feed got a category since) their
    # stream section; idempotent, writes only what changes.
    backfill_sections.start_background()
    logger.info("Section backfill started in the background. Waiting...")

    # Keep the main thread alive so the daemon worker threads stay running.
    worker.join()
