from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class OrderCreate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    amount_paise: Annotated[int, Field(ge=100, le=2**63 - 1)]
    currency: Literal["INR"]
    customer_id: str

    @field_validator("customer_id")
    @classmethod
    def validate_customer_id(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("customer_id must contain non-whitespace text")
        return value
