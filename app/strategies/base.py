from abc import ABC, abstractmethod
import uuid
from app.schemas import PurchaseRequest, PurchaseResponse


class InventoryStrategy(ABC):
    @abstractmethod
    async def reserve(self, event_id: uuid.UUID, payload: PurchaseRequest, db) -> PurchaseResponse:
        """Attempt to claim inventory and create a confirmed order (or return
        the existing one if the idempotency key was already used)."""

    @abstractmethod
    async def check_availability(self, event_id: uuid.UUID, quantity: int, db) -> bool:
        """Read-only check — used by UI/status endpoints, not for booking itself."""
