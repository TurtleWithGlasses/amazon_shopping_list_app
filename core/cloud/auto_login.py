"""Automatic sign-in at launch from the saved "remember me" token."""
import threading

from core.cloud import auth, session_store

ATTEMPTS = 4
RETRY_DELAY = 2.0  # seconds

OK, EXPIRED, OFFLINE, CANCELLED = "ok", "expired", "offline", "cancelled"


def is_invalid_refresh_token(exc: Exception) -> bool:
    """True only for a definitive auth failure (bad/expired/used refresh token),
    NOT a transient/network error. Right after a PC restart the network is often
    not up yet, so restoring the session throws a connection error — we must keep
    the saved "remember me" token in that case instead of logging the user out."""
    status = getattr(exc, "status", None) or getattr(exc, "code", None)
    if status in (400, 401, 403):
        return True
    msg = str(exc).lower()
    return "refresh token" in msg and any(
        w in msg for w in ("invalid", "not found", "expired", "already used", "revoked")
    )


def restore(token: str, cancel: threading.Event) -> str:
    """(Worker thread.) Sign in with the saved token, retrying while there's no
    connection. `cancel` ends the retries. Returns one of the outcomes above."""
    for attempt in range(ATTEMPTS):
        if attempt and cancel.wait(RETRY_DELAY):
            break
        if cancel.is_set():
            break
        try:
            auth.restore_session(token)
        except Exception as exc:
            if is_invalid_refresh_token(exc):
                session_store.clear_session()  # genuine → the user must log in
                return EXPIRED
            continue  # transient: keep the saved token
        # Supabase rotates refresh tokens: the old one is used up, so store the new
        # one here, even if the user has cancelled in the meantime.
        session_store.save_session(auth.current_refresh_token(), auth.current_email() or "")
        return OK
    return CANCELLED if cancel.is_set() else OFFLINE
