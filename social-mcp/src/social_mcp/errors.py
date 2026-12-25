class SocialError(Exception):
    """An error whose message is safe and useful to show to the user."""


class NotSupported(SocialError):
    """The network's official API does not offer this operation."""


class ApiError(SocialError):
    def __init__(self, status: int, host: str, body: str):
        self.status = status
        super().__init__(f"{host} returned HTTP {status}: {body[:1500]}")


class UnknownOutcome(SocialError):
    """A write was sent but no answer arrived, so it may or may not have happened."""
