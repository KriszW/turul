import asyncio

_lock = asyncio.Lock()


async def post_entry(order_id: str, cents: int, currency: str = "EUR") -> None:
    async with _lock:
        print(order_id, cents, currency)
