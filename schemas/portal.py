from pydantic import BaseModel


class PortalBase(BaseModel):
    member_id: str
    domain: str

class PortalCreate(PortalBase):
    pass


class Portal(PortalBase):
    id: int

    class Config:
        from_attributes = True