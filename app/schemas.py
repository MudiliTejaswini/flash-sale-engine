import uuid
from pydantic import BaseModel, Field


class EventCreate(BaseModel):
    name: str
    total_tickets: int = Field(gt=0)


class EventOut(BaseModel):
    id: uuid.UUID
    name: str
    total_tickets: int
    available_tickets: int

    class Config:
        from_attributes = True


class PurchaseRequest(BaseModel):
    buyer_id: str
    quantity: int = Field(default=1, gt=0)
    idempotency_key: str


class PurchaseResponse(BaseModel):
    order_id: uuid.UUID
    event_id: uuid.UUID
    quantity: int
    status: str
