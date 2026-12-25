import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from .. import http, store
from ..errors import ApiError, NotSupported, SocialError, UnknownOutcome
from ..media import Media

Json = dict[str, Any]


class Platform:
    name = ""
    label = ""
    #: What the official API allows. False values raise NotSupported.
    supports: dict[str, bool] = {}
    notes = ""
    #: Refresh when the token has less than this many seconds left.
    refresh_margin = 300

    def __init__(self, account: Json):
        self.account = account
        self.id: str = account["id"]

    # --- tokens ---

    def refresh(self, account: Json) -> Json:
        raise SocialError(f"The {self.label} login expired. Run: social-mcp connect {self.name}")

    def _due(self, account: Json) -> bool:
        expires = account["token"].get("expires_at")
        return bool(expires) and expires - time.time() < self.refresh_margin

    def token(self) -> str:
        if self._due(self.account):
            self.account = store.refresh_account(self.account["key"], self._due, self.refresh)
        return self.account["token"]["access_token"]

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token()}"}

    def api(self, method: str, url: str, headers: dict[str, str] | None = None, **kwargs: Any) -> Json:
        return http.json_request(method, url, headers={**self.headers(), **(headers or {})}, **kwargs)

    # --- operations; each network overrides what its API offers ---

    def _no(self, what: str) -> Any:
        raise NotSupported(f"{self.label} does not offer {what} through its official API. {self.notes}".strip())

    def profile(self) -> Json:
        return self._no("reading the profile")

    def update_profile(self, fields: Json) -> Json:
        return self._no("editing the profile")

    def native_schedule(self, when: datetime, media: list[Media], options: Json) -> Json | None:
        """Extra publish options that make the network itself hold the post, or None."""
        return None

    def publish(self, text: str, media: list[Media], options: Json) -> Json:
        return self._no("publishing")

    def posts(self, limit: int, cursor: str | None) -> Json:
        return self._no("listing posts")

    def update_post(self, post_id: str, fields: Json) -> Json:
        return self._no("editing a published post")

    def delete_post(self, post_id: str) -> Json:
        return self._no("deleting posts")

    def comments(self, post_id: str, limit: int, cursor: str | None) -> Json:
        return self._no("reading comments")

    def reply(self, post_id: str, comment_id: str | None, text: str) -> Json:
        return self._no("replying to comments")

    def hide_comment(self, comment_id: str, hidden: bool) -> Json:
        return self._no("hiding comments")

    def delete_comment(self, comment_id: str) -> Json:
        return self._no("deleting comments")

    def analytics(self, start: date, end: date) -> Json:
        return self._no("account analytics")

    def post_analytics(self, post_id: str) -> Json:
        return self._no("post analytics")


def account(platform: str, id: str, username: str, token: Json, **extra: Any) -> Json:
    return {"key": f"{platform}:{username or id}", "platform": platform, "id": str(id),
            "username": username or str(id), "token": token, "extra": extra}


def expiry(data: Json) -> float | None:
    seconds = data.get("expires_in")
    return time.time() + float(seconds) if seconds else None


def only(fields: Json, allowed: set[str], label: str) -> Json:
    unknown = set(fields) - allowed
    if unknown or not fields:
        raise SocialError(f"{label} accepts these fields: {', '.join(sorted(allowed))}. Got: {', '.join(sorted(fields)) or 'none'}")
    return fields


def attempt(call: Callable[[], Any]) -> Any:
    """Run one report; a metric the account cannot have must not hide the others."""
    try:
        return call()
    except ApiError as exc:
        return {"unavailable": str(exc)[:400]}


def wait_for(check: Callable[[], Any], what: str, timeout: float = 1200, interval: float = 5) -> Any:
    """Poll until check() returns something truthy."""
    deadline = time.time() + timeout
    while True:
        result = check()
        if result:
            return result
        if time.time() > deadline:
            raise UnknownOutcome(f"Timed out waiting for {what}. Check the account before trying again.")
        time.sleep(interval)


def windows(start: date, end: date, days: int) -> list[tuple[date, date]]:
    out = []
    while start <= end:
        stop = min(start + timedelta(days=days - 1), end)
        out.append((start, stop))
        start = stop + timedelta(days=1)
    return out


def epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
