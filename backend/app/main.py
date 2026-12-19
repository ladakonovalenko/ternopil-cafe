import os

from fastapi import FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from app.routers import venues, reviews, search, semantic, analytics
from app.routers.venues import check_admin

# Vercel сам виставляє VERCEL_ENV=production/preview/development — за цим
# ховаємо Swagger/ReDoc і схему OpenAPI на живому проді, лишаючи їх
# доступними в preview-деплоях і локальній розробці, де вони реально
# потрібні для дебагу.
IS_PRODUCTION = os.environ.get("VERCEL_ENV") == "production"

app = FastAPI(
    title="Заклади Тернополя API",
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)

# Звужено до реального фронтенду замість "*" — див. security review.
# Якщо колись підключиш власний домен, додай його в цей список теж.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://ternopil-cafe-frontend.vercel.app",
        "https://ternopilcafes.com",
        "https://www.ternopilcafes.com",
    ],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-Admin-Key", "X-Edit-Token"],
)

app.include_router(venues.router)
app.include_router(reviews.router)
app.include_router(search.router)
app.include_router(semantic.router)  # GET /search/semantic — 404, поки SEMANTIC_SEARCH_ENABLED не ввімкнено
app.include_router(analytics.router)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/admin/verify")
async def verify_admin(request: Request, x_admin_key: str | None = Header(default=None)):
    """Реальна перевірка ключа на сервері — та сама безпечна функція,
    що вже захищає POST/PUT/DELETE. Викликається формою входу в адмінку
    ДО того, як показати дашборд, а не замість перевірки на кожній дії."""
    await check_admin(x_admin_key, request)
    return {"valid": True}
