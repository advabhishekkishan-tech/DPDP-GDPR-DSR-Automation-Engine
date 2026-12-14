"""Transaction-scoped duplicate protection for SQLite and PostgreSQL.

Scope locks serialize checks and writes, including across application workers.
Keys contain only hashed scope identifiers. Always check and write on the same
connection and commit (or close on failure) before releasing the lock.
"""
from hashlib import sha256
import json
from fastapi import HTTPException


def lock_scope(conn, scope: str):
    key = sha256(scope.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT INTO submission_locks (lock_key) VALUES (?) "
        "ON CONFLICT(lock_key) DO UPDATE SET lock_key=excluded.lock_key", (key,))


def normalized(value, *, casefold=False):
    if isinstance(value, str):
        value = " ".join(value.split())
        return value.casefold() if casefold else value
    if isinstance(value, list) or isinstance(value, tuple):
        return [normalized(item, casefold=casefold) for item in value]
    if isinstance(value, dict):
        return {key: normalized(val, casefold=casefold) for key, val in value.items()}
    return value


def payload_key(payload, *, unordered=(), casefold=False):
    data = normalized(payload, casefold=casefold)
    for field in unordered:
        if field in data:
            data[field] = sorted(set(data[field]))
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def duplicate(existing_id):
    raise HTTPException(409, f"An identical record already exists: {existing_id}. Open the existing record instead.")
