from .. import store
from .base import Platform
from .bluesky import Bluesky
from .linkedin import LinkedIn
from .meta import Facebook, Instagram
from .threads import Threads
from .tiktok import TikTok
from .x import X
from .youtube import YouTube

ALL: dict[str, type[Platform]] = {
    cls.name: cls for cls in (YouTube, Instagram, Facebook, TikTok, Threads, X, LinkedIn, Bluesky)
}


def for_account(name: str) -> Platform:
    account = store.get_account(name)
    return ALL[account["platform"]](account)
