import logging
import time
from typing import Dict, Optional

import httpx

log = logging.getLogger(__name__)

BINANCE = "https://api.binance.com/api/v3"
_ALIASES = {"XBT": "BTC", "WETH": "ETH", "WBTC": "BTC"}
_UNSUPPORTED = {"USDT", "USDC", "USD", "DAI", "FDUSD"}


class PriceClient:
    """قیمت لحظه‌ای از Binance (بدون نیاز به کلید). کش کوتاه برای کاهش request."""

    def __init__(self, ttl: float = 20.0):
        self.client = httpx.AsyncClient(timeout=15.0)
        self._cache: Dict[str, tuple] = {}
        self.ttl = ttl

    async def close(self) -> None:
        await self.client.aclose()

    @staticmethod
    def symbol(asset: str) -> Optional[str]:
        a = _ALIASES.get(asset.upper(), asset.upper())
        if a in _UNSUPPORTED or not a.isalnum():
            return None
        return f"{a}USDT"

    async def price(self, asset: str) -> Optional[float]:
        snap = await self.snapshot(asset)
        return snap["price"] if snap else None

    async def snapshot(self, asset: str) -> Optional[dict]:
        sym = self.symbol(asset)
        if not sym:
            return None
        now = time.time()
        cached = self._cache.get(sym)
        if cached and now - cached[0] < self.ttl:
            return cached[1]
        try:
            r = await self.client.get(f"{BINANCE}/ticker/24hr", params={"symbol": sym})
            if r.status_code != 200:
                return None
            d = r.json()
            snap = {"price": float(d["lastPrice"]), "change_24h": float(d["priceChangePercent"]),
                    "volume_usd": float(d["quoteVolume"])}
            self._cache[sym] = (now, snap)
            return snap
        except Exception as e:  # noqa: BLE001
            log.warning("price fetch failed %s: %s", sym, e)
            return None
