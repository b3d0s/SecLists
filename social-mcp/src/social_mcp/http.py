"""HTTP helper. Errors never include request URLs or headers, which can carry secrets."""

import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import ApiError, SocialError, UnknownOutcome

client = httpx.Client(timeout=httpx.Timeout(60, read=300, write=600))


def request(method: str, url: str, *, ok: tuple[int, ...] = (), **kwargs: Any) -> httpx.Response:
    """Send a request. Only GETs are retried: repeating a write could publish twice."""
    host = urlsplit(url).hostname or "?"
    attempts = 3 if method == "GET" else 1
    for attempt in range(1, attempts + 1):
        last = attempt == attempts
        try:
            response = client.request(method, url, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            if last:
                raise SocialError(f"Could not connect to {host} ({type(exc).__name__}).") from None
        except httpx.HTTPError as exc:
            if method != "GET":
                raise UnknownOutcome(
                    f"No answer from {host} ({type(exc).__name__}). The action may have gone "
                    "through: check the account before trying again."
                ) from None
            if last:
                raise SocialError(f"Request to {host} failed ({type(exc).__name__}).") from None
        else:
            if response.is_success or response.status_code in ok:
                return response
            if last or response.status_code not in (429, 500, 502, 503, 504):
                raise ApiError(response.status_code, host, response.text)
        time.sleep(attempt)
    raise AssertionError("unreachable")


def json_request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    response = request(method, url, **kwargs)
    if not response.content:
        return {}
    data = response.json()
    return data if isinstance(data, dict) else {"data": data}
