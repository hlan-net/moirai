import os
import jwt
import datetime
import logging
from functools import wraps
from flask import Blueprint, request, jsonify, g
from api.extensions import AUTH_RATE_LIMIT, AUTH_RATE_LIMIT_KEY, limiter
from api.bluesky_ops import bluesky_credentials
from api.passwords import hash_password, verify_password
from api.db import (
    get_user_by_email,
    create_user,
    fetch_from_couchdb,
    update_couchdb_doc,
)
import requests
from .auth_utils import (
    JWT_SECRET_KEY,
    JWT_ALGORITHM,
    ADMIN_USERNAME,
    verify_auth_header,
)

auth_blueprint = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)

# Constants
JSON_CONTENT_TYPE = "application/json"
ERROR_FAILED_TO_CREATE_USER = "Failed to create user"
ERROR_REGISTRATION_CLOSED = "Registration is closed; ask an admin for an account"
# What `_get_or_create_github_user` answers in place of a role when the
# GitHub user has no account and none may be made.
REGISTRATION_CLOSED = "registration_closed"

# Configuration
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days for now


def get_auth_config():
    """Returns the effective auth configuration (Env vars override DB)."""
    # Fetch config from DB
    config_doc = fetch_from_couchdb("config", "main") or {}

    # Env vars take precedence for "hardcoded" deployments, but if missing, fallback to DB
    # Actually, usually Env vars > DB > Default.
    # But for "UI configuration", we might want DB to override Env if DB value is set?
    # Let's stick to standard: Env > DB > Default.
    # If user wants to configure via UI, they shouldn't set Env vars.

    return {
        "github_client_id": os.environ.get("GITHUB_CLIENT_ID")
        or config_doc.get("github_client_id", ""),
        "github_client_secret": os.environ.get("GITHUB_CLIENT_SECRET")
        or config_doc.get("github_client_secret", ""),
    }


def registration_allowed() -> bool:
    """May somebody without an account make one (#452)?

    Off unless `ALLOW_REGISTRATION` says otherwise: a signed-in user reads
    everything and can use the deployment's models, so an instance that can
    be reached from the internet must not hand out accounts by default. An
    admin adds users with the MCP tool `add_user`.
    """
    return os.environ.get("ALLOW_REGISTRATION", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def get_public_auth_config():
    """Returns auth config safe for unauthenticated clients."""
    config = get_auth_config()
    # Sign-in needs the secret too: with the id alone the page would offer a
    # button whose return `github_login()` refuses.
    github_ready = config.get("github_client_id") and config.get("github_client_secret")
    return {
        "github_client_id": config["github_client_id"] if github_ready else "",
        "allow_registration": registration_allowed(),
        # Whether an article can be shared to Bluesky (#379): both of the
        # deployment's credentials are set. Never the credentials.
        "bluesky_enabled": all(bluesky_credentials()),
    }


def bluesky_handle_for_caller() -> dict:
    """The handle of the deployment's Bluesky account, for a signed-in caller (#483).

    The person who shares sees the account the post goes out under. The
    route is open to anybody, so an anonymous caller is not told which
    account the deployment posts from, nor whether it has one; only the
    handle, never the app password. Empty when sharing is off.
    """
    signed_in, _, _ = verify_auth_header(request.headers.get("Authorization"))
    if not signed_in:
        return {}
    handle, app_password = bluesky_credentials()
    return {"bluesky_handle": handle if handle and app_password else ""}


@auth_blueprint.route("/config", methods=["GET"])
def auth_config():
    return jsonify({**get_public_auth_config(), **bluesky_handle_for_caller()})


def _json_object() -> dict:
    """The request body when it is a JSON object, else an empty dict."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _credentials() -> tuple[str | None, str | None]:
    """Email and password of the request body, each only when a string.

    The email goes into a Mango selector: an object in its place
    (``{"$gt": null}``) would be read as an operator and match any user.
    """
    data = _json_object()
    email = data.get("email")
    password = data.get("password")
    return (
        email if isinstance(email, str) else None,
        password if isinstance(password, str) else None,
    )


def _github_exchange_code_for_token(code, client_id, client_secret):
    token_url = "https://github.com/login/oauth/access_token"
    headers = {"Accept": JSON_CONTENT_TYPE}
    payload = {"client_id": client_id, "client_secret": client_secret, "code": code}
    res = requests.post(token_url, json=payload, headers=headers, timeout=10)
    res.raise_for_status()
    return res.json()


def _github_fetch_profile(access_token):
    user_res = requests.get(
        "https://api.github.com/user",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": JSON_CONTENT_TYPE,
        },
        timeout=10,
    )
    user_res.raise_for_status()
    return user_res.json()


def _github_fetch_primary_email(access_token):
    emails_res = requests.get(
        "https://api.github.com/user/emails",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": JSON_CONTENT_TYPE,
        },
        timeout=10,
    )
    if emails_res.ok:
        for e in emails_res.json():
            if e.get("primary") and e.get("verified"):
                return e.get("email")
    return None


def _get_or_create_github_user(email, github_id):
    user = get_user_by_email(email)
    if user:
        return user["_id"], user.get("role", "user")

    if not registration_allowed():
        return None, REGISTRATION_CLOSED

    user_doc = {
        "email": email,
        "password_hash": "",
        "role": "user",
        "settings": {},
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "auth_provider": "github",
        "github_id": github_id,
    }
    success, result = create_user(user_doc)
    if not success:
        return None, None
    return result, "user"


@auth_blueprint.route("/login/github", methods=["POST"])
@limiter.limit(AUTH_RATE_LIMIT, key_func=AUTH_RATE_LIMIT_KEY)
def github_login():
    code = _json_object().get("code")
    if not code or not isinstance(code, str):
        return jsonify({"message": "Code required"}), 400

    config = get_auth_config()
    client_id = config["github_client_id"]
    client_secret = config["github_client_secret"]

    if not client_id or not client_secret:
        return jsonify({"message": "GitHub Login not configured"}), 501

    try:
        token_data = _github_exchange_code_for_token(code, client_id, client_secret)
        if "error" in token_data:
            return (
                jsonify(
                    {"message": f"GitHub Error: {token_data.get('error_description')}"}
                ),
                400,
            )

        access_token = token_data.get("access_token")
        if not access_token:
            return jsonify({"message": "Failed to retrieve access token"}), 400

        github_user = _github_fetch_profile(access_token)
        email = github_user.get("email") or _github_fetch_primary_email(access_token)

        if not email:
            return (
                jsonify({"message": "No verified email found for GitHub account"}),
                400,
            )

        user_id, role = _get_or_create_github_user(email, github_user.get("id"))
        if not user_id and role == REGISTRATION_CLOSED:
            return jsonify({"message": ERROR_REGISTRATION_CLOSED}), 403
        if not user_id:
            return jsonify({"message": ERROR_FAILED_TO_CREATE_USER}), 500

        app_token = create_access_token({"sub": user_id, "email": email, "role": role})
        return jsonify(
            {
                "access_token": app_token,
                "token_type": "bearer",
                "user_id": user_id,
                "email": email,
                "role": role,
            }
        )

    except Exception as e:
        logger.error(f"GitHub Auth Error: {e}")
        return jsonify({"message": "GitHub Authentication Failed"}), 500


def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(
        minutes=ACCESS_TOKEN_EXPIRE_MINUTES
    )
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)
    return encoded_jwt


# Auth Middleware / Decorator
def verify_request_auth():
    """Verify request using either JWT (Bearer) or Basic Auth."""
    auth_header = request.headers.get("Authorization")
    if not auth_header:
        # Check for access_token in query param (compatibility)
        token = request.args.get("access_token")
        if token:
            auth_header = f"Bearer {token}"

    success, message, payload = verify_auth_header(auth_header)
    if success and payload:
        # Map sub to user_id for Flask 'g' context
        g.user_id = payload.get("sub")
        g.user_email = payload.get("email")
        g.user_role = payload.get("role", "user")

        # Additional DB check for Basic Auth mapping if needed
        if g.user_id == "system" and g.user_role == "admin":
            admin_email = f"{ADMIN_USERNAME}@localhost.local"
            user = get_user_by_email(admin_email)
            if user:
                g.user_id = user.get("_id")
                g.user_email = user.get("email", admin_email)

    return success, message


def verify_jwt_in_request():
    """Legacy helper for backward compatibility."""
    return verify_request_auth()


def jwt_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        success, message = verify_request_auth()
        if not success:
            response = jsonify({"message": message})
            response.status_code = 401
            return response

        return f(*args, **kwargs)

    return decorated


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not hasattr(g, "user_role") or g.user_role != "admin":
            return jsonify({"message": "Admin privilege required"}), 403
        return f(*args, **kwargs)

    return jwt_required(decorated)


# Routes


@auth_blueprint.route("/register", methods=["POST"])
@limiter.limit(AUTH_RATE_LIMIT, key_func=AUTH_RATE_LIMIT_KEY)
def register():
    if not registration_allowed():
        return jsonify({"message": ERROR_REGISTRATION_CLOSED}), 403

    email, password = _credentials()

    if not email or not password:
        return jsonify({"message": "Email and password required"}), 400

    hashed = hash_password(password)
    user_doc = {
        "email": email,
        "password_hash": hashed,
        "role": "user",  # Default role
        "settings": {},
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    # Make the first user admin (optional convenience)
    # Check if any users exist? (Skipping for now)

    success, result = create_user(user_doc)
    if not success:
        return jsonify({"message": result}), 400

    return jsonify({"message": "User registered successfully", "user_id": result}), 201


@auth_blueprint.route("/login", methods=["POST"])
@limiter.limit(AUTH_RATE_LIMIT, key_func=AUTH_RATE_LIMIT_KEY)
def login():
    email, password = _credentials()
    if not email or not password:
        return jsonify({"message": "Invalid credentials"}), 401

    user = get_user_by_email(email)
    if not user or not verify_password(password, user.get("password_hash", "")):
        return jsonify({"message": "Invalid credentials"}), 401

    token = create_access_token(
        {"sub": user["_id"], "email": user["email"], "role": user.get("role", "user")}
    )

    return jsonify(
        {
            "access_token": token,
            "token_type": "bearer",
            "user_id": user["_id"],
            "email": user["email"],
            "role": user.get("role", "user"),
        }
    )


@auth_blueprint.route("/me", methods=["GET"])
@jwt_required
def get_me():
    if g.user_id == "system":
        return jsonify(
            {
                "_id": "system",
                "email": g.user_email,
                "role": g.user_role,
                "settings": {},
            }
        )

    user = fetch_from_couchdb("users", g.user_id)
    if not user:
        return jsonify({"message": "User not found"}), 404

    # strip sensitive data
    user.pop("password_hash", None)
    return jsonify(user)


@auth_blueprint.route("/me/settings", methods=["PUT"])
@jwt_required
def update_my_settings():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"message": "Settings must be a JSON object"}), 400
    user = fetch_from_couchdb("users", g.user_id)
    if not user:
        return jsonify({"message": "User not found"}), 404

    current_settings = user.get("settings", {})
    current_settings.update(data)
    user["settings"] = current_settings

    if update_couchdb_doc("users", g.user_id, user):
        return jsonify({"status": "updated", "settings": current_settings})
    else:
        return jsonify({"message": "Failed to update settings"}), 500
