from dataclasses import dataclass
from datetime import datetime
from typing import AsyncIterator, Optional


@dataclass
class RawNews:
    source: str
    url: str
    title: str
    content: str
    published_at: Optional[datetime] = None


class NewsSource:
    name: str = "base"

    async def fetch(self) -> AsyncIterator[RawNews]:  # pragma: no cover
        raise NotImplementedError
        yield  # noqa
