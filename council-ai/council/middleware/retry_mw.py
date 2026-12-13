"""Compatibility adapter. Counselor dispatch owns all retries."""

from ..providers.contracts import Recovery
from . import Middleware


class RetryMiddleware(Middleware):
    """Translate historical retry counts to a single bounded attempt policy."""

    def __init__(self, max_retries: int = 3, backoff: float = 1.5) -> None:
        self.max_retries = max_retries
        self.backoff = backoff
        self.policy = Recovery(
            max_attempts=max_retries + 1, initial_delay=1.0, multiplier=max(1.0, backoff)
        )
