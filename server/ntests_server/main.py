"""The app: the API routes, plus the built admin site at / when apps/admin/dist exists.

Run locally: uvicorn ntests_server.main:app --port 8090   (after `alembic upgrade head`)
"""

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .api import admin, auth, device
from .config import settings


def create_app() -> FastAPI:
    app = FastAPI(title='ntests server', version=__version__, docs_url='/api/docs', redoc_url=None, openapi_url='/api/openapi.json')
    for r in (auth.router, device.router, admin.router):
        app.include_router(r)

    @app.get('/api/health', tags=['ops'])
    def health() -> dict[str, str]:
        return {'status': 'ok', 'version': __version__}

    @app.middleware('http')
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('Referrer-Policy', 'no-referrer')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        if not request.url.path.startswith('/api/docs'):
            response.headers.setdefault('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        if request.url.path.startswith(('/api/', '/v1/')):
            response.headers.setdefault('Cache-Control', 'no-store')
        return response

    dist = settings().admin_dist
    if (dist / 'index.html').exists():
        app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='assets')

        @app.get('/{path:path}', include_in_schema=False)
        def admin_site(path: str):
            # The admin site routes in the browser, so any page that isn't an API or a file gets index.html
            if path.startswith(('api/', 'v1/')):
                return JSONResponse({'detail': 'Not found'}, status_code=404)
            file = (dist / path).resolve()
            if path and file.is_file() and file.is_relative_to(dist.resolve()):
                return FileResponse(file)
            return FileResponse(dist / 'index.html')

    return app


app = create_app()
