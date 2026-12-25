from dataclasses import dataclass


@dataclass
class OrderPlaced:
    orderId: str
    totalCents: int
