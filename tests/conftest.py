"""Shared fixtures for the unit test suite."""

import pytest

from api.llm import catalog

_real_fetch_catalog_doc = catalog._fetch_catalog_doc


@pytest.fixture
def real_fetch_catalog_doc():
    """The un-patched CouchDB fetch, for tests of the fetch itself."""
    return _real_fetch_catalog_doc


@pytest.fixture(autouse=True)
def registration_open(monkeypatch):
    """Tests make their users by registering; the switch is off by default (#452)."""
    monkeypatch.setenv("ALLOW_REGISTRATION", "true")


@pytest.fixture(autouse=True)
def no_catalog_document(monkeypatch):
    """Unit tests never reach CouchDB for the admin-edited model catalog."""
    monkeypatch.setattr(catalog, "_fetch_catalog_doc", lambda: None)
    catalog.invalidate_catalog_cache()
    yield
    catalog.invalidate_catalog_cache()


@pytest.fixture(autouse=True)
def history_entries(request, monkeypatch):
    """The entries written to the History (#532), instead of a CouchDB.

    Every write to an Issue adds to the History; a unit test has no database
    for it. The integration tests keep the real write.
    """
    from api import history

    written: list[dict] = []
    if request.node.get_closest_marker("integration") is None:

        def keep(db_name: str, doc: dict) -> bool:
            written.append(doc)
            return True

        monkeypatch.setattr(history, "create_couchdb_doc", keep)
        # An Issue an entry refers to is looked up to be named; not found.
        monkeypatch.setattr(history, "fetch_from_couchdb", lambda db, doc_id: None)
    return written


@pytest.fixture(autouse=True)
def no_pds_lookup(monkeypatch):
    """No test looks up a Bluesky account's server on the network (#562).

    Without BLUESKY_PDS_URL the sign-in asks DNS and the PLC directory where
    the handle lives; a unit test goes to the default instead. The tests of
    the lookup itself patch the resolver.
    """
    from api import bluesky_ops

    monkeypatch.delenv("BLUESKY_PDS_URL", raising=False)
    monkeypatch.setattr(bluesky_ops, "_discovered_pds", lambda handle: None)


@pytest.fixture(autouse=True)
def share_claims(request, monkeypatch):
    """The claims written for shares of an Issue (#506), instead of a CouchDB.

    A share claims its Issue with a conditional write before anything else;
    a unit test has no database for it, so the write succeeds and is kept
    here. The tests of the claim itself give it a store that can conflict.
    """
    from api import bluesky_ops

    written: list[dict] = []
    if request.node.get_closest_marker("integration") is None:

        def keep(db_name: str, doc: dict) -> tuple[str, str | None]:
            written.append(doc)
            return "ok", "2-claimed"

        monkeypatch.setattr(bluesky_ops, "put_couchdb_doc_if_current", keep)
    return written
