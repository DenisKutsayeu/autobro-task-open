import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
import uvicorn
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.gzip import GZipMiddleware

from config import Config
from helpers.mobile_session import (
    MOBILE_SESSION_COOKIE,
    MOBILE_SESSION_MAX_AGE_SECONDS,
)
from helpers.webhook_logging import WebhookAccessLogFilter

from routers.bizproc import (
    BIZPROC_WEBHOOK_PATH,
    BizprocWebhookPathMiddleware,
    bizproc_router,
)
from routers.bizproc_worker import bizproc_worker_router
from routers.installation import installation_router
from routers.main import main_router


app = FastAPI(title="object-accounting")
templates = Jinja2Templates(directory="templates")
app.mount("/static", StaticFiles(directory="static"), name="static")
app.add_middleware(
    SessionMiddleware,
    secret_key=Config.SECRET_KEY,
    session_cookie="oa_session",
    max_age=MOBILE_SESSION_MAX_AGE_SECONDS,
    same_site="none",
    https_only=True,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(BizprocWebhookPathMiddleware)

app.include_router(installation_router)
app.include_router(main_router)
app.include_router(bizproc_router)
app.include_router(bizproc_worker_router)
logging.getLogger("uvicorn.access").addFilter(
    WebhookAccessLogFilter(BIZPROC_WEBHOOK_PATH),
)


def _is_html_navigation_request(request: Request) -> bool:
    """Определяет, что запрос ожидает HTML-документ, а не JSON/API-ответ."""
    if request.method.upper() != "GET":
        return False

    accept = request.headers.get("accept", "").lower()
    sec_fetch_dest = request.headers.get("sec-fetch-dest", "").lower()
    requested_with = request.headers.get("x-requested-with", "").lower()
    content_type = request.headers.get("content-type", "").lower()

    if requested_with == "xmlhttprequest":
        return False

    if "application/json" in content_type:
        return False

    return "text/html" in accept or sec_fetch_dest in {"document", "iframe"}


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Перенаправляет document-запросы на страницу переавторизации при 401 и 403."""
    if exc.status_code in {401, 403} and _is_html_navigation_request(request):
        if exc.status_code == 401:
            request.session.clear()
        response = RedirectResponse(url="/main/reauthorize", status_code=303)
        if exc.status_code == 401:
            response.delete_cookie(key="oa_session", secure=True, samesite="none")
            response.delete_cookie(
                key=MOBILE_SESSION_COOKIE,
                secure=True,
                samesite="none",
            )
        return response

    return await default_http_exception_handler(request, exc)


@app.get("/health")
async def health_check():
    """Проверка состояния приложения."""
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
