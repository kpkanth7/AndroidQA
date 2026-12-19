"""Immutable cart expectations, independent of the app's subtotal calculation."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .utils.schemas import Verification


class CartLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    product: str = Field(min_length=1)
    unit_cents: int = Field(gt=0)
    quantity: int = Field(gt=0)


class CartJourney(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    version: Literal[1]
    source: str = Field(pattern=r"^[0-9a-f]{40}$")
    package: Literal["com.example.jetsnack"]
    api: Literal[33]
    locale: Literal["en-US"]
    cart: tuple[CartLine, ...] = Field(min_length=1)
    action: Literal["Increase", "Remove item"]
    product: str
    changes: Literal[1, 5] = 1
    max_retries: Literal[0, 1]

    @model_validator(mode="after")
    def validate_target(self):
        products = {line.product for line in self.cart}
        if len(products) != len(self.cart) or self.product not in products:
            raise ValueError("Cart must contain unique products including the action target")
        if self.changes == 5 and (self.action != "Increase" or self.max_retries != 1):
            raise ValueError("The fifth-request journey requires one bounded retry")
        if self.changes == 1 and self.max_retries != 0:
            raise ValueError("Single changes must not be retried")
        return self

    def expected(self, after: int) -> dict:
        rows = {item.product: {"quantity": item.quantity, "unit_cents": item.unit_cents}
                for item in self.cart}
        if after:
            if self.action == "Increase":
                rows[self.product]["quantity"] += after
            else:
                del rows[self.product]
        return {"items": rows, "subtotal_cents": sum(r["quantity"] * r["unit_cents"] for r in rows.values())}


def verify_cart(expected: dict, observed: dict, *, initial: bool = False) -> Verification:
    """An invalid starting cart cannot establish a regression in the action."""
    if observed.get("subtotal_cents") is None or observed.get("items") is None:
        return Verification(status="inconclusive", reason="Missing cart items or subtotal")
    for field in ("items", "subtotal_cents"):
        if expected[field] != observed[field]:
            return Verification(status="inconclusive" if initial else "failed",
                                reason=f"{field}: expected {expected[field]}, observed {observed[field]}")
    return Verification(status="passed", reason="Products, unit prices, quantities and subtotal match")
