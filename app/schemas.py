from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class FirmCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class FirmOut(BaseModel):
    id: UUID
    name: str


class ClientCreate(BaseModel):
    opaque_ref: str = Field(min_length=1, max_length=200)


class ClientOut(BaseModel):
    id: UUID
    opaque_ref: str


class IngestRow(BaseModel):
    external_id: str | None = Field(default=None, max_length=200)
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    amount_cents: int = Field(gt=0)
    occurred_at: datetime
    client_ref: str = Field(min_length=1, max_length=200)
    counterparty_ref: str | None = None

    @model_validator(mode="after")
    def validate_transfer(self):
        if self.kind == "transfer" and not self.counterparty_ref:
            raise ValueError("counterparty_ref is required for transfers")
        if self.kind != "transfer" and self.counterparty_ref:
            raise ValueError("counterparty_ref is only valid for transfers")
        return self


class IngestRequest(BaseModel):
    rows: list[dict]


class IngestResult(BaseModel):
    accepted: list[dict]
    rejected: list[dict]


class CorrectRequest(BaseModel):
    external_id: str | None = Field(default=None, max_length=200)
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    amount_cents: int = Field(gt=0)
    occurred_at: datetime
    client_ref: str = Field(min_length=1, max_length=200)
    counterparty_ref: str | None = None

    @model_validator(mode="after")
    def validate_transfer(self):
        if self.kind == "transfer" and not self.counterparty_ref:
            raise ValueError("counterparty_ref is required for transfers")
        if self.kind != "transfer" and self.counterparty_ref:
            raise ValueError("counterparty_ref is only valid for transfers")
        return self


class BalanceOut(BaseModel):
    firm_id: UUID
    client_ref: str
    as_of: date
    balance_cents: int
