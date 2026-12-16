from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    SecretStr,
    field_validator,
)


MAX_BIZPROC_ID = 2**31 - 1
BizprocId = Annotated[int, Field(gt=0, le=MAX_BIZPROC_ID, strict=True)]


class BizprocOpenRequest(BaseModel):
    workflow_id: str
    user_id: PositiveInt

    @field_validator("workflow_id")
    @classmethod
    def validate_workflow_id(cls, value: str) -> str:
        if value.strip() in {"", "0"} or "{=" in value:
            raise ValueError("Некорректный ID экземпляра БП")
        return value

    @field_validator("user_id", mode="before")
    @classmethod
    def normalize_user_id(cls, value: object) -> int:
        if type(value) is int:
            return value
        if isinstance(value, str):
            digits = value.removeprefix("user_")
            if digits.isascii() and digits.isdecimal():
                return int(digits)
        raise ValueError("Укажите один положительный ID сотрудника")


class BizprocSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_id: str = Field(min_length=1)
    access_token: SecretStr = Field(min_length=1)


class BizprocSessionResponse(BaseModel):
    user_id: BizprocId
    session_token: str


class BizprocCommandsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shown_task_ids: list[BizprocId]


class BizprocCommand(BaseModel):
    task_id: int
    remaining_ms: int
