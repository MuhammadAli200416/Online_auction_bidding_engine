"""Request bodies. Only TYPES are checked here (is it a number, a date...).

Business rules such as "amount must be positive" or "at least one increment
above the high bid" are checked by the database procedures, which answer
with a status code. Checking them here too would split the rules across
two places, which CLAUDE.md forbids.
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class UserIn(BaseModel):
    name: str
    email: str
    role: Literal["bidder", "seller", "admin"] = "bidder"
    balance: Decimal = Decimal(0)


class AmountIn(BaseModel):
    amount: Decimal


class ItemDetails(BaseModel):
    condition: str | None = None
    weight_kg: Decimal | None = None
    dimensions: str | None = None


class AuctionIn(BaseModel):
    seller_id: int
    category_id: int
    item_type: Literal["electronics", "vehicle", "collectible"]
    title: str
    description: str | None = None
    start_price: Decimal
    min_increment: Decimal
    ends_at: datetime | None = Field(None, description="closing time; or give duration_minutes")
    duration_minutes: int | None = None
    details: ItemDetails | None = None
    subtype: dict = Field(default_factory=dict,
                          description='subtype columns, e.g. {"brand": "X", "model": "Y", "warranty_months": 12}')
    snipe_window_seconds: int = 10
    extend_by_seconds: int = 30


class BidIn(BaseModel):
    bidder_id: int
    amount: Decimal


class MaxBidIn(BaseModel):
    bidder_id: int
    max_amount: Decimal


class CloseIn(BaseModel):
    force: bool = False
