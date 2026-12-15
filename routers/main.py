from fastapi import APIRouter, Depends, Form, Request
from starlette.responses import RedirectResponse

from b24.client import Bitrix24Error
from crud.portal import portal_crud
from crud.user import user_crud
from helpers.db_utils import short_session
from helpers.mobile_session import (
    MOBILE_SESSION_COOKIE,
    MOBILE_SESSION_MAX_AGE_SECONDS,
)
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from routers.dependencies import ensure_csrf_token, require_session
from services.bitrix.session import BitrixAuthPayload, BitrixSessionService

main_router = APIRouter(prefix="/main", tags=["main"])
templates = Jinja2Templates(directory="templates")
bitrix_session_service = BitrixSessionService()


async def _render_main_page_response(
    request: Request,
    portal_id: int,
    user_id: int,
) -> HTMLResponse:
    """Формирует стартовую страницу приложения для авторизованного пользователя."""
    async with short_session() as session:
        user = await user_crud.get_by_id(session, user_id, portal_id)
    return templates.TemplateResponse(
        request,
        "main.html",
        {"request": request, "user_name": user.name},
    )


@main_router.post("/start", response_class=HTMLResponse)
async def main(
    request: Request,
    member_id: str = Form(...),
    auth_id: str = Form(..., alias="AUTH_ID"),
    refresh_id: str = Form(..., alias="REFRESH_ID"),
):
    async with short_session() as session:
        portal = await portal_crud.get_portal_by_member_id(session, member_id)
    if not portal:
        return RedirectResponse(url="/installation/install", status_code=303)

    try:
        session_data = await bitrix_session_service.bootstrap_from_bitrix(
            BitrixAuthPayload(
                member_id=member_id,
                access_token=auth_id,
                refresh_token=refresh_id,
            ),
            portal,
        )
    except Bitrix24Error:
        request.session.clear()
        return RedirectResponse(
            url="/main/reauthorize",
            status_code=303,
        )
    csrf_token = ensure_csrf_token(request)
    mobile_sid = bitrix_session_service.store_request_session(
        request,
        session_data,
        csrf_token,
    )

    response = await _render_main_page_response(
        request=request,
        portal_id=session_data.portal_id,
        user_id=session_data.user_id,
    )
    response.set_cookie(
        key=MOBILE_SESSION_COOKIE,
        value=mobile_sid,
        max_age=MOBILE_SESSION_MAX_AGE_SECONDS,
        secure=True,
        httponly=False,
        samesite="none",
    )
    return response


@main_router.get("/main-page", response_class=HTMLResponse)
async def main_page(
    request: Request,
    session_data: dict = Depends(require_session),
):
    user_id = session_data["user_id"]
    portal_id = session_data["portal_id"]
    return await _render_main_page_response(
        request=request,
        portal_id=portal_id,
        user_id=user_id,
    )


@main_router.get("/reauthorize", response_class=HTMLResponse)
async def reauthorize_page(request: Request):
    """Отображает страницу повторной авторизации после истечения сессии."""
    response = templates.TemplateResponse(
        request,
        "session_expired.html",
        {"request": request},
    )
    response.delete_cookie(
        key=MOBILE_SESSION_COOKIE,
        secure=True,
        httponly=False,
        samesite="none",
    )
    return response
