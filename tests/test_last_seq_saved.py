"""A listener's place in a changes feed counts as saved on any answer CouchDB
gives to a write it took: 200, 201, and 202 from a cluster short of quorum."""

import logging
from unittest.mock import MagicMock, patch

import pytest

from tasks.agent_orchestrator import AgentOrchestrator
from tasks.annotation_worker import AnnotationWorker
from tasks.enrichment_worker import EnrichmentWorker
from tasks.event_worker import EventGroupWorker

SAVERS = [
    ("tasks.agent_orchestrator", AgentOrchestrator, "_save_last_seq"),
    ("tasks.annotation_worker", AnnotationWorker, "_save_last_seq"),
    ("tasks.enrichment_worker", EnrichmentWorker, "save_last_seq"),
    ("tasks.event_worker", EventGroupWorker, "_save_seq"),
]


def _save(module: str, listener: type, method: str, status: int) -> None:
    stored = MagicMock(status_code=200)
    stored.json.return_value = {"_rev": "1-a", "value": "3-x"}
    written = MagicMock(status_code=status, text='{"ok":true,"id":"x","rev":"2-b"}')
    with (
        patch(f"{module}.requests.get", return_value=stored),
        patch(f"{module}.requests.put", return_value=written),
    ):
        getattr(listener(), method)("7-x")


@pytest.mark.parametrize("module, listener, method", SAVERS)
@pytest.mark.parametrize("status", [200, 201, 202])
def test_a_write_couchdb_took_is_not_an_error(
    module: str,
    listener: type,
    method: str,
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR):
        _save(module, listener, method, status)
    assert not caplog.records


@pytest.mark.parametrize("module, listener, method", SAVERS)
def test_a_refused_write_is_logged_with_its_status(
    module: str, listener: type, method: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        _save(module, listener, method, 409)
    assert len(caplog.records) == 1
    assert "409" in caplog.records[0].getMessage()
