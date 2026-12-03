from fastapi import HTTPException

from app.strategies.base import InventoryStrategy
from app.strategies.pooled import PooledInventoryStrategy
from app.strategies.seated import SeatedInventoryStrategy

# One strategy per inventory mode. To support a new kind of inventory,
# write a new InventoryStrategy and add one line here.
_STRATEGIES = {
    "pooled": PooledInventoryStrategy(),
    "seated": SeatedInventoryStrategy(),
}


def get_strategy(mode: str) -> InventoryStrategy:
    strategy = _STRATEGIES.get(mode)
    if strategy is None:
        raise HTTPException(400, f"Unknown inventory mode: {mode}")
    return strategy
