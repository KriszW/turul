from .bus import bus
from .events import OrderPlaced
from .journal import post_entry


@bus.subscribe("orders.placed")
async def on_order(event: OrderPlaced) -> None:
    await post_entry(event.orderId, event.totalCents)
