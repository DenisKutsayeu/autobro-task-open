from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, relationship


class Base(DeclarativeBase):
    pass


class Portal(Base):
    __tablename__ = "portals"

    id = Column(Integer, primary_key=True)
    member_id = Column(String, nullable=False, unique=True)
    domain = Column(String, nullable=True)
    installer_user_id = Column(Integer, nullable=True)
    credentials = relationship("Credential", back_populates="portal")
    portal_users = relationship("BitrixUser", back_populates="portal", cascade="all, delete-orphan")


class Credential(Base):
    __tablename__ = "credentials"
    __table_args__ = (
        UniqueConstraint("portal_id", "user_id", name="uq_credentials_portal_user"),
    )

    id = Column(Integer, primary_key=True)
    access_token = Column(String, nullable=False)
    refresh_token = Column(String, nullable=False)
    user_id = Column(Integer, nullable=True)
    portal_id = Column(Integer, ForeignKey("portals.id"))
    portal = relationship("Portal", back_populates="credentials")


class BitrixUser(Base):
    __tablename__ = "bitrix_users"

    id = Column(Integer, primary_key=True, autoincrement=False)
    name = Column(String(255), nullable=True)
    last_name = Column(String(255), nullable=True)
    portal_id = Column(
        Integer,
        ForeignKey("portals.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        index=True,
    )

    portal = relationship("Portal", back_populates="portal_users")


class BizprocTaskCommand(Base):
    __tablename__ = "bizproc_task_commands"

    portal_id = Column(Integer, ForeignKey("portals.id"), primary_key=True)
    user_id = Column(Integer, primary_key=True)
    task_id = Column(Integer, primary_key=True)
    workflow_id = Column(String, nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False)
    closed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_bizproc_task_commands_open_by_recipient",
            "portal_id",
            "user_id",
            "received_at",
            postgresql_where=closed_at.is_(None),
        ),
    )
