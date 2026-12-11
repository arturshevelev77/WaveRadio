"""Пароли, токены сессий и проверка авторизации."""
import hashlib
import hmac
import secrets
import time

from .config import ITERS, SESSION_SEC


def hash_pw(password, salt, iters=ITERS):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def new_session(store, uid):
    token = secrets.token_urlsafe(32)
    now = time.time()
    store.q("DELETE FROM sessions WHERE expires < ?", (now,), commit=True)
    store.q("INSERT INTO sessions(th, user_id, expires) VALUES(?,?,?)",
            (sha(token), uid, now + SESSION_SEC), commit=True)
    return token


def session_user(store, token, now=None):
    if not token:
        return None
    return store.q(
        "SELECT u.id, u.name FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.th = ? AND s.expires > ?",
        (sha(token), now or time.time()), one=True)


def verify_password(password, row):
    return hmac.compare_digest(hash_pw(password, row["salt"], row["iters"]), row["hash"])
