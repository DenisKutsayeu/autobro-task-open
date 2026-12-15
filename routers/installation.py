from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from services.installation import InstallPayload, InstallationService



installation_router = APIRouter(prefix="/installation", tags=["installation"])
templates = Jinja2Templates(directory="templates")

installation_service = InstallationService()


@installation_router.api_route("/install", methods=["POST", "GET", "HEAD"], response_class=HTMLResponse)
async def install(
    request: Request,
):
    if request.method == "HEAD":
        return HTMLResponse(content="", status_code=200)

    if request.method == "POST":
        form = await request.form()
        payload = InstallPayload(
            member_id=form.get("member_id") or form.get("auth[member_id]"),
            access_token=form.get("AUTH_ID") or form.get("auth[access_token]"),
            refresh_token=form.get("REFRESH_ID") or form.get("auth[refresh_token]"),
            domain=request.query_params.get("DOMAIN"),
        )
        result = await installation_service.install(payload)
        if not result.success:
            return HTMLResponse(
                content=result.error_message or "Отсутствуют данные для установки",
                status_code=400,
            )

    return templates.TemplateResponse(
        request,
        "install.html",
        {"request": request},
    )
