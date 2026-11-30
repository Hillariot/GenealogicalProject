from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=1, max_length=255, description="Логин, созданный оператором")
    password: SecretStr = Field(min_length=1, max_length=1024, description="Пароль учётной записи")


class UserRead(BaseModel):
    id: str
    login: str
    role: Literal["viewer", "researcher"]


class SessionRead(BaseModel):
    expires_at: datetime
    csrf_token: str
    user: UserRead


class TokenRead(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: UserRead
