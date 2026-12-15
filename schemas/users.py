from pydantic import BaseModel
from typing import Optional

class BitrixUserBase(BaseModel):
    id: int
    name: Optional[str] = None
    last_name: Optional[str] = None

    class Config:
        from_attributes = True  # для совместимости с SQLAlchemy (ранее orm_mode = True)

class BitrixUserCreate(BitrixUserBase):
    @classmethod
    def from_bitrix(cls, raw_data: dict) -> "BitrixUserCreate":
        """
        Преобразует сырые данные из Bitrix24 API в валидную схему.
        """
        return cls(
            id=int(raw_data.get("ID")),
            name=raw_data.get("NAME") or None,
            last_name=raw_data.get("LAST_NAME") or None,
        )

class BitrixUserUpdate(BaseModel):
    name: Optional[str] = None
    last_name: Optional[str] = None

    class Config:
        from_attributes = True