from fastapi import APIRouter, Request, Response, status
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from loguru import logger
from starlette.exceptions import HTTPException


bizproc_worker_router = APIRouter(prefix="/bizproc/worker", tags=["bizproc"])
templates = Jinja2Templates(directory="templates")
_LOADING_OVERTIME = "ERROR_PLACEMENT_LOADING_OVERTIME"


@bizproc_worker_router.post("", response_class=HTMLResponse)
async def render_bizproc_worker(request: Request) -> HTMLResponse:
    """Сразу возвращает фоновую страницу встраивания."""
    return templates.TemplateResponse(request, "bizproc_worker.html")


@bizproc_worker_router.post(
    "/error", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
)
async def handle_bizproc_worker_error(request: Request) -> None:
    """Записывает код отключения фоновой точки встраивания."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    try:
        if content_type == "application/json":
            payload = await request.json()
            timed_out = payload == _LOADING_OVERTIME or (
                isinstance(payload, dict) and _LOADING_OVERTIME in payload.values()
            )
        else:
            async with request.form() as form:
                timed_out = _LOADING_OVERTIME in form.values()
    except (HTTPException, ValueError):
        return
    if timed_out:
        logger.warning(_LOADING_OVERTIME)
