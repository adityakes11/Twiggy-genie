from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from app.api import register_commerce_routes
from app.auth_api import register_auth_routes
from app.commerce import CommerceError
from app.database import create_schema
from app.genie_api import register_genie_routes
from app.mcp_server import mcp, mcp_asgi_app


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    create_schema()
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Twiggy Commerce API", version="0.1.0", lifespan=lifespan)
register_commerce_routes(app)
register_auth_routes(app)
register_genie_routes(app)


@app.middleware("http")
async def prevent_private_response_caching(
    request: Request,
    call_next: RequestResponseEndpoint,
) -> Response:
    response = await call_next(request)
    if request.url.path.startswith(("/api/", "/mcp")):
        response.headers["Cache-Control"] = "private, no-store"
    return response


@app.exception_handler(CommerceError)
async def commerce_error_handler(_: Request, error: CommerceError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"detail": error.detail},
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.mount("/", mcp_asgi_app)
