from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Iterable, Mapping

from .models import CatalogIngredient


class IngredientCatalog:
    """食材端数据的本地适配器。

    生产集成时可替换为 HTTP/RPC 客户端。数据维护模块不向此对象写数据，
    只读取食材标识、单位、每份用量、版本和启用状态。
    """

    def __init__(self, ingredients: Iterable[CatalogIngredient | Mapping] = ()):
        self._lock = threading.RLock()
        self._items: dict[str, CatalogIngredient] = {}
        for item in ingredients:
            self.upsert(item)

    @classmethod
    def from_json_file(cls, path: str | Path) -> "IngredientCatalog":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        items = raw["ingredients"] if isinstance(raw, dict) else raw
        return cls(items)

    def upsert(self, item: CatalogIngredient | Mapping) -> CatalogIngredient:
        parsed = item if isinstance(item, CatalogIngredient) else CatalogIngredient.from_mapping(item)
        with self._lock:
            self._items[parsed.ingredient_id] = parsed
        return parsed

    def get(self, ingredient_id: str) -> CatalogIngredient | None:
        with self._lock:
            return self._items.get(ingredient_id)

    def all(self) -> list[CatalogIngredient]:
        with self._lock:
            return sorted(self._items.values(), key=lambda x: x.ingredient_id)

