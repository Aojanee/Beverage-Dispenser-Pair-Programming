from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_iso_utc(value: str, field_name: str = "timestamp") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty ISO-8601 string")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def require_plain_int(name: str, value: Any, *, minimum: int | None = None) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def require_nonempty_text(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True)
class CatalogIngredient:
    """食材端提供的基础配置快照。"""

    ingredient_id: str
    name: str
    unit: str
    amount_per_serving: int
    version: int = 1
    enabled: bool = True

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "CatalogIngredient":
        return cls(
            ingredient_id=require_nonempty_text("ingredient_id", raw.get("ingredient_id")),
            name=require_nonempty_text("name", raw.get("name")),
            unit=require_nonempty_text("unit", raw.get("unit")),
            amount_per_serving=require_plain_int(
                "amount_per_serving", raw.get("amount_per_serving"), minimum=1
            ),
            version=require_plain_int("version", raw.get("version", 1), minimum=1),
            enabled=bool(raw.get("enabled", True)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ingredient_id": self.ingredient_id,
            "name": self.name,
            "unit": self.unit,
            "amount_per_serving": self.amount_per_serving,
            "version": self.version,
            "enabled": self.enabled,
        }


@dataclass
class SnapshotItem:
    ingredient_id: str
    servings: int
    amount_per_serving: int
    unit: str
    ingredient_version: int
    recipe_version: int | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "SnapshotItem":
        if not isinstance(raw, Mapping):
            raise ValueError("each snapshot item must be an object")
        recipe_version = raw.get("recipe_version")
        if recipe_version is not None:
            recipe_version = require_plain_int("recipe_version", recipe_version, minimum=1)
        return cls(
            ingredient_id=require_nonempty_text("ingredient_id", raw.get("ingredient_id")),
            servings=require_plain_int("servings", raw.get("servings"), minimum=1),
            amount_per_serving=require_plain_int(
                "amount_per_serving",
                raw.get("amount_per_serving"),
                minimum=1,
            ),
            unit=require_nonempty_text("unit", raw.get("unit")),
            ingredient_version=require_plain_int(
                "ingredient_version",
                raw.get("ingredient_version"),
                minimum=1,
            ),
            recipe_version=recipe_version,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "ingredient_id": self.ingredient_id,
            "servings": self.servings,
            "amount_per_serving": self.amount_per_serving,
            "unit": self.unit,
            "ingredient_version": self.ingredient_version,
            "recipe_version": self.recipe_version,
        }


@dataclass(frozen=True)
class NormalizedItem:
    ingredient_id: str
    servings: int
    amount_per_serving: int
    unit: str
    base_amount: int
    ingredient_version: int
    recipe_version: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ingredient_id": self.ingredient_id,
            "servings": self.servings,
            "amount_per_serving": self.amount_per_serving,
            "unit": self.unit,
            "base_amount": self.base_amount,
            "ingredient_version": self.ingredient_version,
            "recipe_version": self.recipe_version,
        }


@dataclass
class OperationResult:
    success: bool
    code: str
    message: str
    order_id: str | None = None
    released: bool = False
    stock_deducted: bool = False
    reservation_status: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "code": self.code,
            "message": self.message,
            "order_id": self.order_id,
            "released": self.released,
            "stock_deducted": self.stock_deducted,
            "reservation_status": self.reservation_status,
            "data": self.data,
        }

