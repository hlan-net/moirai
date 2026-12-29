"""What start-up does: the admin user it makes, and where the cleanup runs."""

from unittest.mock import patch

import pytest

from api.auth_utils import admin_email_of, verify_basic_auth
from tasks import init


@pytest.mark.parametrize(
    "username, email",
    [
        ("admin", "admin@localhost.local"),
        # A name that is already an address is the email as it is.
        ("lari@localhost.local", "lari@localhost.local"),
        ("lari@example.org", "lari@example.org"),
    ],
)
def test_the_admin_email_of_a_username(username: str, email: str) -> None:
    assert admin_email_of(username) == email


def test_basic_auth_names_the_same_admin_email() -> None:
    with (
        patch("api.auth_utils.ADMIN_USERNAME", "lari@example.org"),
        patch("api.auth_utils.ADMIN_PASSWORD", "secret"),
    ):
        payload = verify_basic_auth("lari@example.org", "secret")
    assert payload is not None
    assert payload["email"] == "lari@example.org"


def _ensure(users: dict[str, dict], username: str = "lari@example.org"):
    """Run ensure_default_user against the users of ``users`` (by email)."""
    env = {"ADMIN_USERNAME": username, "ADMIN_PASSWORD": "secret"}
    with (
        patch.dict("os.environ", env),
        patch("tasks.init.get_user_by_email", side_effect=users.get),
        patch("tasks.init.update_couchdb_doc_safe", return_value=True) as update,
        patch("tasks.init.create_user", return_value=(True, "new-id")) as create,
        patch("tasks.init.hash_password", return_value="hashed"),
    ):
        init.ensure_default_user()
    return update, create


def test_an_admin_made_with_the_domain_twice_is_renamed_in_place() -> None:
    doubled = {
        "_id": "u1",
        "email": "lari@example.org@localhost.local",
        "role": "admin",
    }
    update, create = _ensure({doubled["email"]: doubled})
    # The same document: its id, and what belongs to that user, stay.
    update.assert_called_once_with("users", "u1", {"email": "lari@example.org"})
    create.assert_not_called()


def test_an_admin_that_exists_under_the_address_is_left_alone() -> None:
    users = {
        "lari@example.org": {"_id": "u0", "email": "lari@example.org"},
        "lari@example.org@localhost.local": {
            "_id": "u1",
            "email": "lari@example.org@localhost.local",
            "role": "admin",
        },
    }
    update, create = _ensure(users)
    update.assert_not_called()
    create.assert_not_called()


def test_a_user_who_is_no_admin_is_not_renamed() -> None:
    other = {"_id": "u1", "email": "lari@example.org@localhost.local", "role": "user"}
    update, create = _ensure({other["email"]: other})
    update.assert_not_called()
    assert create.call_args.args[0]["email"] == "lari@example.org"


def test_a_plain_username_makes_the_admin_as_before() -> None:
    update, create = _ensure({}, username="admin")
    update.assert_not_called()
    assert create.call_args.args[0]["email"] == "admin@localhost.local"


def test_a_failed_rename_makes_no_second_admin() -> None:
    doubled = {
        "_id": "u1",
        "email": "lari@example.org@localhost.local",
        "role": "admin",
    }
    env = {"ADMIN_USERNAME": "lari@example.org", "ADMIN_PASSWORD": "secret"}
    with (
        patch.dict("os.environ", env),
        patch(
            "tasks.init.get_user_by_email", side_effect={doubled["email"]: doubled}.get
        ),
        patch("tasks.init.update_couchdb_doc_safe", return_value=False),
        patch("tasks.init.create_user") as create,
    ):
        init.ensure_default_user()
    create.assert_not_called()


def test_initialising_the_database_starts_no_cleanup() -> None:
    # The scheduler and the API initialise the database too (#545).
    with (
        patch("tasks.init.init_db") as init_db,
        patch("tasks.init.ensure_default_user") as ensure_user,
        patch("tasks.init.CleanupTask") as cleanup,
    ):
        init.run()
    init_db.assert_called_once_with()
    ensure_user.assert_called_once_with()
    cleanup.assert_not_called()


def test_the_cleanup_is_started_on_request() -> None:
    with patch("tasks.init.CleanupTask") as cleanup:
        started = init.start_cleanup()
    cleanup.return_value.start.assert_called_once_with()
    assert started is cleanup.return_value


def test_only_the_worker_starts_the_cleanup() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    starters = sorted(
        path.name
        for path in root.glob("*.py")
        if "start_cleanup(" in path.read_text(encoding="utf-8")
    )
    assert starters == ["run_worker.py"]
