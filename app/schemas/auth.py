"""
Pydantic v2 schemas for Authentication requests and responses.
"""

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshTokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    refresh_token: SecretStr = Field(min_length=1, max_length=1024)


class UserResponse(BaseModel):
    id: str
    username: str
    role: str

    model_config = ConfigDict(from_attributes=True)

class ActivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False, hide_input_in_errors=True)
    code: SecretStr = Field(min_length=32, max_length=32)
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,49}$")
    password: SecretStr = Field(min_length=12, max_length=128)

    @field_validator("password")
    @classmethod
    def valid_password(cls, value):
        password = value.get_secret_value()
        if not password.strip() or "\x00" in password:
            raise ValueError("Invalid password")
        return value
