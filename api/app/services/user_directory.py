"""Read the Keycloak identity directory using a dedicated service account."""

import re
from urllib.parse import quote

import httpx

from app.core.config import settings


class DirectoryUnavailable(Exception):
    pass


def find_keycloak_users(query, ids, allowed_subjects, *, offset=0, limit=25, excluded_ids=()):
    if allowed_subjects is not None:
        if not allowed_subjects:
            return []
        if ids:
            ids = [subject for subject in ids if subject in allowed_subjects]
            if not ids:
                return []
    if not settings.KEYCLOAK_DIRECTORY_CLIENT_SECRET:
        raise DirectoryUnavailable("The Keycloak user directory is not configured")

    keycloak = settings.KEYCLOAK_URL.rstrip("/")
    realm = quote(settings.KEYCLOAK_REALM, safe="")
    users_url = f"{keycloak}/admin/realms/{realm}/users"

    excluded_ids = set(excluded_ids)

    def selectable(user):
        return (user.get("enabled") and user.get("id") and user.get("username")
                and not user.get("serviceAccountClientId")
                and not user["username"].startswith("service-account-")
                and user["id"] not in excluded_ids
                and (allowed_subjects is None or user["id"] in allowed_subjects))

    try:
        with httpx.Client(timeout=5) as client:
            token = client.post(
                f"{keycloak}/realms/{realm}/protocol/openid-connect/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": settings.KEYCLOAK_DIRECTORY_CLIENT_ID,
                    "client_secret": settings.KEYCLOAK_DIRECTORY_CLIENT_SECRET,
                },
            ).raise_for_status().json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}
            if ids:
                users = []
                for subject in dict.fromkeys(ids):
                    if subject in {".", ".."} or not re.fullmatch(r"[\w.:-]{1,254}", subject):
                        continue
                    response = client.get(f"{users_url}/{quote(subject, safe='')}", headers=headers)
                    if response.status_code != 404:
                        user = response.raise_for_status().json()
                        if selectable(user) and user["id"] == subject:
                            users.append(user)
                return users

            users, directory_offset = [], 0
            while len(users) < limit:
                params = {"enabled": "true", "first": directory_offset, "max": 50}
                if query:
                    params["search"] = query
                page = client.get(users_url, params=params, headers=headers).raise_for_status().json()
                matches = [user for user in page if selectable(user)]
                users.extend(matches[offset:])
                offset = max(offset - len(matches), 0)
                if len(page) < 50:
                    break
                directory_offset += len(page)
            return users[:limit]
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise DirectoryUnavailable("The Keycloak user directory is temporarily unavailable") from error
