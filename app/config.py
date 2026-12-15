import re
from typing import Self

from pydantic import PostgresDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: PostgresDsn

    razorpay_key_id: SecretStr | None = None
    razorpay_key_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None

    admin_token: SecretStr | None = None
    reconciliation_enabled: bool = False

    @field_validator(
        "razorpay_key_id",
        "razorpay_key_secret",
        "razorpay_webhook_secret",
        "admin_token",
        mode="before",
    )
    @classmethod
    def blank_credentials_are_unset(cls, value: str) -> str | None:
        return None if value == "" else value

    @model_validator(mode="after")
    def validate_razorpay_credentials(self) -> Self:
        if self.razorpay_key_id is None and self.razorpay_key_secret is None:
            return self
        if (
            self.razorpay_key_id is None
            or not re.fullmatch(
                r"rzp_test_[A-Za-z0-9]+", self.razorpay_key_id.get_secret_value()
            )
            or self.razorpay_key_secret is None
            or not re.fullmatch(r"[!-~]+", self.razorpay_key_secret.get_secret_value())
        ):
            raise ValueError(
                "Razorpay credentials must be a complete test-mode key pair"
            )
        return self
