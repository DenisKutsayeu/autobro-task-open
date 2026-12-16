import os
from dotenv import load_dotenv


basedir = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(basedir, ".env"))


class Config:
    POSTGRES_USER = os.getenv("POSTGRES_USER", "")
    POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "")
    POSTGRES_DB = os.getenv("POSTGRES_DB", "")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SECRET_KEY = os.getenv("SECRET_KEY", "")
    ASYNC_DATABASE_URI = os.getenv("ASYNC_DATABASE_URI", "")
    CLIENT_ID = os.getenv("CLIENT_ID", "")
    CLIENT_SECRET = os.getenv("CLIENT_SECRET", "")
    BIZPROC_WEBHOOK_SECRET = os.getenv("BIZPROC_WEBHOOK_SECRET", "")
    BIZPROC_PORTAL_DOMAIN = os.getenv("BIZPROC_PORTAL_DOMAIN", "")
    BIZPROC_PUBLIC_BASE_URL = os.getenv("BIZPROC_PUBLIC_BASE_URL", "")
    DB_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "5"))
    DB_MAX_OVERFLOW = int(os.getenv("DB_MAX_OVERFLOW", "3"))
    DB_POOL_TIMEOUT = int(os.getenv("DB_POOL_TIMEOUT", "30"))
    DB_POOL_RECYCLE = int(os.getenv("DB_POOL_RECYCLE", "1800"))
    BITRIX_HTTP_TIMEOUT = float(os.getenv("BITRIX_HTTP_TIMEOUT", "100"))
    BITRIX_HTTP_CONNECT_TIMEOUT = float(os.getenv("BITRIX_HTTP_CONNECT_TIMEOUT", "5"))
