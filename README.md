# Куди підеш — пошук закладів Тернополя

Вебзастосунок для пошуку й рекомендації закладів Тернополя (кав’ярні, ресторани, бари, місця для прогулянок) з пошуком природною мовою на основі LLM.

- Робочий сайт: https://ternopilcafes.com
- Курсова робота: «Розробка серверної частини веб-застосунку для пошуку закладів з використанням LLM-технологій», ЛНУ імені Івана Франка, 2026

## Архітектура

Монорепозиторій із двох незалежних проєктів, кожен розгортається на Vercel окремо:

| Частина | Технології | Розгортання |
|---|---|---|
| `backend/` | Python 3, FastAPI, asyncpg, Pydantic, Google Gemini (google-genai), Cloudinary | Vercel Serverless Functions (ASGI) |
| `frontend/` | React, Vite, Tailwind CSS, Leaflet / OpenStreetMap, PWA | Vercel (статичний SPA + функція `/api/og`) |
| База даних | PostgreSQL (Neon, пулований рядок підключення) | хмара Neon |

Клієнт і сервер працюють на різних доменах і обмінюються даними у форматі JSON через HTTPS; доступ між доменами налаштовано через CORS.

## Структура репозиторію

```
backend/
  api/index.py          точка входу для Vercel
  app/main.py           FastAPI, CORS, заголовки безпеки
  app/database.py       пул з’єднань asyncpg
  app/models.py         моделі Pydantic (валідація)
  app/rate_limit.py     ліміти запитів (rate_limits)
  app/routers/
    venues.py           заклади, підпис Cloudinary
    reviews.py          анонімні відгуки
    search.py           LLM-пошук і схожі заклади
    analytics.py        перегляди й статистика
  schema.sql            схема бази даних
  migration-*.sql       міграції
  tests/                автотести pytest
frontend/
  src/components/       компоненти React
  src/api.js            звернення до REST API
  src/i18n/             українська та англійська
  api/og.js             прев’ю посилань (Open Graph)
*.mjs                   скрипти імпорту й експорту
```

## REST API (17 ендпоінтів)

| Метод | Шлях | Доступ |
|---|---|---|
| GET | `/health` | публічний |
| GET | `/admin/verify` | адмін (`X-Admin-Key`) |
| GET | `/venues` | публічний |
| GET | `/venues/{id}` | публічний |
| POST | `/venues` | адмін |
| PUT | `/venues/{id}` | адмін |
| DELETE | `/venues/{id}` | адмін |
| POST | `/venues/upload-signature` | адмін |
| GET | `/venues/{id}/reviews` | публічний |
| POST | `/venues/{id}/reviews` | публічний, анонімний |
| PUT | `/venues/{id}/reviews/{review_id}/mine` | автор відгуку (`X-Edit-Token`) |
| DELETE | `/venues/{id}/reviews/{review_id}/mine` | автор відгуку (`X-Edit-Token`) |
| DELETE | `/venues/{id}/reviews/{review_id}` | адмін |
| POST | `/search` | публічний, `{"query": "..."}` |
| GET | `/search/{venue_id}/similar` | публічний |
| POST | `/analytics/pageview` | публічний |
| GET | `/analytics/stats` | адмін |

Інтерактивна документація (Swagger UI) доступна за адресою `/docs` під час локальної розробки; у робочому середовищі її вимкнено.

## Безпека

- Адмін-ключ передається в заголовку `X-Admin-Key` і порівнюється за сталий час (`hmac.compare_digest`).
- Обмеження частоти запитів зберігається в PostgreSQL (атомарний `INSERT … ON CONFLICT DO UPDATE`): пошук – 10 запитів на хвилину, адмін-дії – 5, редагування відгуку – 10.
- IP-адреси зберігаються лише як солоний хеш SHA-256.
- Завантаження фото – підписане сервером (SHA-1, `allowed_formats`), секрет Cloudinary не покидає сервер.
- Заголовки безпеки: HSTS, Content-Security-Policy, X-Frame-Options, X-Content-Type-Options, Referrer-Policy.

## Локальний запуск

Серверна частина:

```
cd backend
pip install -r requirements.txt
cp .env.example .env   # заповнити змінні
uvicorn app.main:app --reload
```

Клієнтська частина:

```
cd frontend
npm install
cp env.example .env.local
# VITE_API_BASE_URL=http://localhost:8000
npm run dev
```

Змінні оточення серверної частини: `DATABASE_URL`, `ADMIN_API_KEY`, `GEMINI_API_KEY`, `IP_HASH_SALT`, `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET`.

## Тести

```
cd backend
pip install -r requirements-dev.txt
pytest -v
```

11 автотестів перевіряють автентифікацію адмін-ендпоінтів, обмеження частоти запитів і приховування документації в робочому середовищі.
