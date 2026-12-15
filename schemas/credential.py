from typing import Optional

from pydantic import BaseModel


class CredentialBase(BaseModel):
    access_token: str
    refresh_token: str
    user_id: Optional[int] = None


class CredentialCreate(CredentialBase):
    pass


class Credential(CredentialBase):
    id: int
    portal_id: int

    class Config:
        from_attributes = True