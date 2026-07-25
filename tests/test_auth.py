"""Passwords, sessions and who is allowed to do what."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.auth import (
    COOKIE_NAME,
    AuthError,
    create_session,
    hash_password,
    is_loopback,
    is_secure_request,
    lookup_session,
    verify_password,
)
from vi.cli import main as cli_main

from .conftest import ProjectFactory, make_users, signed_in


@pytest.fixture
def app(make_project: ProjectFactory):  # type: ignore[no-untyped-def]
    config = make_project()
    make_users(config, ("ana", "inspector"), ("mgr", "manager"))
    application = create_app(config.root, auth_required=True)
    application.state.test_config = config
    try:
        yield application
    finally:
        application.state.store.close()
        application.state.runtime.close()


# --------------------------------------------------------------------------
# hashing
# --------------------------------------------------------------------------


def test_a_password_round_trips() -> None:
    encoded = hash_password("correct horse")
    assert encoded != "correct horse", "the password itself is never stored"
    assert verify_password("correct horse", encoded)
    assert not verify_password("Correct horse", encoded)


def test_the_same_password_hashes_differently_each_time() -> None:
    # argon2 salts, so two accounts with the same password do not look alike in
    # the database or in the event log.
    assert hash_password("same") != hash_password("same")


def test_an_empty_password_is_refused() -> None:
    with pytest.raises(AuthError):
        hash_password("")


def test_an_account_with_no_password_cannot_be_verified() -> None:
    # The implicit `local` account of a --no-auth project has an empty hash. It
    # must not become reachable over the network by supplying an empty password.
    assert not verify_password("", "")
    assert not verify_password("anything", "")


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------


def test_a_session_resolves_and_then_expires(make_project: ProjectFactory) -> None:
    from vi.indexing import ObjectIndex
    from vi.store import RuntimeStore

    config = make_project()
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        user = store.ensure_user("ana", role="inspector", password_hash=hash_password("ana"))
        token = create_session(store.conn, user.id, days=7)
        assert lookup_session(store.conn, token).user_id == user.id
        assert lookup_session(store.conn, "not-a-token") is None

        store.conn.execute("UPDATE sessions SET expires_ts = '2020-01-01T00:00:00'")
        store.conn.commit()
        assert lookup_session(store.conn, token) is None
        # Expired sessions are deleted, not merely ignored, so the table does
        # not grow without bound and the idle sweep sees the truth.
        assert store.conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 0
    finally:
        store.close()
        index.close()


def test_the_token_is_not_stored(make_project: ProjectFactory) -> None:
    from vi.indexing import ObjectIndex
    from vi.store import RuntimeStore

    config = make_project()
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        user = store.ensure_user("ana", role="inspector")
        token = create_session(store.conn, user.id, days=7)
        stored = [row["token_hash"] for row in store.conn.execute("SELECT * FROM sessions")]
        # Reading the database — from a backup, a copy, a support dump — must
        # not hand anybody a live session.
        assert token not in stored
    finally:
        store.close()
        index.close()


# --------------------------------------------------------------------------
# the login endpoint
# --------------------------------------------------------------------------


def test_everything_needs_a_session(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(app) as client:
        for path in ("/api/project", "/api/resume", "/api/objects", "/api/me", "/api/next"):
            assert client.get(path).status_code == 401, path
        assert client.post("/api/result", json={}).status_code == 401
        assert client.post("/api/batch", json={}).status_code == 401


def test_the_login_page_needs_nothing(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(app) as client:
        assert client.get("/login").status_code == 200
        # The form has to know what to pre-fill before anyone has signed in, and
        # this is all it learns.
        body = client.get("/api/batch-defaults").json()
        assert set(body) == {"project", "size", "max"}


def test_a_wrong_password_and_an_unknown_user_are_indistinguishable(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(app) as client:
        wrong = client.post("/api/login", json={"name": "ana", "password": "nope"})
        unknown = client.post("/api/login", json={"name": "nobody", "password": "nope"})
    assert wrong.status_code == unknown.status_code == 401
    # Otherwise the form tells anyone who asks who works on this project.
    assert wrong.json() == unknown.json()


def test_signing_in_sets_a_restrictive_cookie(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(app) as client:
        response = client.post("/api/login", json={"name": "ana", "password": "ana"})
        header = response.headers["set-cookie"]
    assert "httponly" in header.lower()
    assert "samesite=lax" in header.lower()
    assert "path=/" in header.lower()
    # Not Secure here: the test client speaks plain HTTP, and marking the cookie
    # Secure would make the browser drop it and login fail with no explanation.
    assert "secure" not in header.lower()


def test_the_cookie_is_secure_behind_a_tls_proxy() -> None:
    assert is_secure_request("https", None) is True
    # Caddy terminates TLS in Phase 4, so the app sees http and must be told.
    assert is_secure_request("http", "https") is True
    assert is_secure_request("http", "https,http") is True
    assert is_secure_request("http", None) is False


def test_signing_out_ends_the_session(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=3) as client:
        assert client.get("/api/me").status_code == 200
        client.post("/api/logout")
        assert client.get("/api/me").status_code == 401


def test_a_stale_cookie_is_rejected(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(app) as client:
        client.cookies.set(COOKIE_NAME, "made-up-token")
        assert client.get("/api/me").status_code == 401


# --------------------------------------------------------------------------
# roles
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/api/admin/results", "/api/admin/agreement", "/api/admin/inspectors"]
)
def test_an_inspector_may_not_see_the_admin_views(app, path: str) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=1) as client:
        response = client.get(path)
    # 403, not 401: they are signed in, they simply may not do this. The browser
    # needs to tell those two apart to know whether to offer a login form.
    assert response.status_code == 403


def test_a_manager_may(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "mgr", "mgr", size=1) as client:
        assert client.get("/api/admin/results").status_code == 200


def test_an_inspector_may_not_revert_someone_elses_record(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana:
        object_id = ana.get("/api/resume").json()["object_id"]
        ana.post(
            "/api/result",
            json={"kind": "submit", "object_id": object_id,
                  "form": {"quality": "good", "z_vi": 1.0}},
        )
        response = ana.post("/api/admin/revert", json={"user": "ana", "object_id": object_id})
    assert response.status_code == 403


# --------------------------------------------------------------------------
# the --no-auth escape hatch
# --------------------------------------------------------------------------


def test_no_auth_serves_as_the_local_account(make_project: ProjectFactory) -> None:
    config = make_project()
    with TestClient(create_app(config.root, auth_required=False)) as client:
        assert client.get("/api/project").json()["user"] == "local"


def test_no_auth_refuses_a_public_interface(
    make_project: ProjectFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    config = make_project()
    # Without a password on the door, listening on a public interface would hand
    # the whole record to anyone who found the port. Refused, not warned about.
    code = cli_main(["serve", "--project", str(config.root), "--host", "0.0.0.0", "--no-auth"])
    assert code == 2
    assert "loopback" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", ""])
def test_loopback_hosts_are_recognised(host: str) -> None:
    assert is_loopback(host)


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.com"])
def test_public_hosts_are_not(host: str) -> None:
    assert not is_loopback(host)
