"""Media given by the user: an http(s) URL or a local image/video file."""

import mimetypes
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import http
from .errors import ApiError, SocialError


@dataclass
class Media:
    source: str
    kind: str  # "image" or "video"
    mime: str

    @property
    def is_url(self) -> bool:
        return self.source.startswith(("http://", "https://"))

    @contextmanager
    def file(self) -> Iterator[Path]:
        """A local file with the content; URLs are downloaded to a temporary file."""
        if not self.is_url:
            yield Path(self.source)
            return
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"media{mimetypes.guess_extension(self.mime) or ''}"
            try:
                with http.client.stream("GET", self.source, follow_redirects=True) as response:
                    if not response.is_success:
                        raise ApiError(response.status_code, "media host", "could not download the media")
                    with path.open("wb") as out:
                        for block in response.iter_bytes():
                            out.write(block)
            except httpx.HTTPError as exc:
                raise SocialError(f"Could not download the media ({type(exc).__name__}).") from None
            yield path


def parse(source: str) -> Media:
    is_url = source.startswith(("http://", "https://"))
    if not is_url:
        path = Path(source).expanduser()
        if not path.is_file():
            raise SocialError(f"Media file not found: {source}")
        source = str(path.resolve())
    name = urlsplit(source).path if is_url else source
    mime = mimetypes.guess_type(name)[0] or ""
    if not mime and is_url:
        try:
            head = http.client.head(source, follow_redirects=True)
            mime = head.headers.get("content-type", "").split(";")[0]
        except httpx.HTTPError:
            pass
    kind = mime.split("/")[0]
    # Only images and videos: this also keeps other local files from being uploaded.
    if kind not in ("image", "video"):
        raise SocialError(f"Not recognised as an image or a video: {source}")
    return Media(source, kind, mime)


def blocks(path: Path, start: int = 0, length: int | None = None) -> Iterator[bytes]:
    """Stream part of a file without loading it into memory."""
    left = path.stat().st_size - start if length is None else length
    with path.open("rb") as handle:
        handle.seek(start)
        while left > 0:
            block = handle.read(min(1 << 20, left))
            if not block:
                return
            left -= len(block)
            yield block
