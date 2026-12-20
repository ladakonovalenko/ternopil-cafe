# 📘 Куди підеш — пошук закладів Тернополя

> Вебзастосунок для пошуку й рекомендації закладів Тернополя (кав’ярні, ресторани, бари, місця для прогулянок) з пошуком природною мовою на основі LLM.

- Робочий сайт: https://ternopilcafes.com
- Репозиторій: https://github.com/ladakonovalenko/ternopil-cafe

---

## 👤 Автор

- **ПІБ**: Коноваленко Лада
- **Група**: ФеІ-25
- **Керівник**: Демків Лідія Степанівна, кандидат фізико-математичних наук, доцент кафедри системного проектування
- **Дата виконання**: 12.12.2026

Курсова робота «Розробка серверної частини веб-застосунку для пошуку закладів з використанням LLM-технологій», ЛНУ імені Івана Франка, факультет електроніки та комп’ютерних технологій, 2026.

---

## 📌 Загальна інформація

- **Тип проєкту**: вебзастосунок (REST API + односторінковий клієнт, PWA)
- **Мова програмування**: Python 3 (серверна частина), JavaScript (клієнтська частина), SQL
- **Фреймворки / Бібліотеки**: FastAPI, Pydantic, asyncpg, google-genai (Gemini), React, Vite, Tailwind CSS, Leaflet
- **Сервіси**: PostgreSQL (Neon), Google Gemini API, Cloudinary, Vercel

---

## 🧠 Опис функціоналу

- 🔎 Пошук закладів природною мовою («тиха кав’ярня в центрі») — модель Gemini обирає 3–5 закладів лише з власної бази й пояснює вибір
- 🧭 Підбір схожих закладів, фільтри за категорією, карта OpenStreetMap, пошук «поруч зі мною»
- ⭐ Анонімні відгуки без реєстрації та самостійне редагування власного відгуку за токеном
- 🛠️ Адмін-панель: додавання, редагування й видалення закладів, завантаження фото, модерація відгуків, статистика відвідувань
- 📊 Власна аналітика відвідувань без cookies (лише солоний хеш IP)
- 🔐 Обмеження частоти запитів у PostgreSQL, перевірка адмін-ключа, підписане завантаження фото, заголовки безпеки
- 🌐 REST API (17 ендпоінтів) для взаємодії клієнта й сервера у форматі JSON
- 📱 Українська та англійська мови, світла й темна тема, встановлення на телефон (PWA), голосовий пошук

---

## 🧱 Опис основних класів / файлів

| Клас / Файл | Призначення |
|---|---|
| `backend/api/index.py` | Точка входу для Vercel (імпортує застосунок FastAPI) |
| `backend/app/main.py` | Створення застосунку, CORS, `/health`, `/admin/verify` |
| `backend/app/database.py` | Підключення до PostgreSQL через asyncpg |
| `backend/app/models.py` | Pydantic-моделі `VenueIn`, `ReviewIn`, `SearchRequest`, `SearchResponse` тощо |
| `backend/app/rate_limit.py` | Атомарне обмеження частоти запитів (таблиця `rate_limits`) |
| `backend/app/routers/venues.py` | CRUD закладів, підпис завантаження в Cloudinary |
| `backend/app/routers/reviews.py` | Анонімні відгуки, редагування за `X-Edit-Token`, модерація |
| `backend/app/routers/search.py` | LLM-пошук (`POST /search`) і схожі заклади |
| `backend/app/routers/analytics.py` | Облік переглядів і статистика для адміна |
| `backend/schema.sql`, `migration-*.sql` | Схема бази даних і міграції |
| `backend/tests/` | Автотести pytest |
| `frontend/src/main.jsx`, `App.jsx` | Точка входу клієнта, стан і навігація |
| `frontend/src/api.js` | Усі звернення до REST API |
| `frontend/src/components/` | Компоненти React: `Hero`, `VenueGrid`, `VenueDetail`, `MapView`, `ReviewForm`, `AdminPanel` та ін. |
| `frontend/src/i18n/` | Переклади українською та англійською |
| `frontend/api/og.js` | Serverless-функція прев’ю посилань (Open Graph) |
| `frontend/public/sw.js`, `manifest.webmanifest` | Service Worker і маніфест PWA |
| `*.mjs` (корінь) | Скрипти імпорту й експорту закладів |

---

## ▶️ Як запустити проєкт "з нуля"

### 1. Встановлення інструментів

- Python 3.10+ і pip
- Node.js 18+ і npm
- Git
- База PostgreSQL: обліковий запис Neon (https://neon.com) або локальний PostgreSQL
- Ключ Gemini API: https://aistudio.google.com/apikey
- Обліковий запис Cloudinary — лише для завантаження фото з адмін-панелі

### 2. Клонування репозиторію

```bash
git clone https://github.com/ladakonovalenko/ternopil-cafe.git
cd ternopil-cafe
```

### 3. Створення бази даних

Виконати в SQL Editor Neon (або через `psql`) по черзі:

```bash
psql "$DATABASE_URL" -f backend/schema.sql
psql "$DATABASE_URL" -f backend/migration-working-hours.sql
psql "$DATABASE_URL" -f backend/migration-review-edit-token.sql
psql "$DATABASE_URL" -f backend/migration-rate-limits.sql
psql "$DATABASE_URL" -f backend/migration-page-views.sql
```

### 4. Встановлення залежностей

```bash
# Backend
cd backend
pip install -r requirements.txt

# Frontend
cd ../frontend
npm install
```

### 5. Створення `.env` файлів

#### Для backend (`backend/.env`, зразок — `backend/.env.example`):

```
DATABASE_URL=postgresql://user:password@ep-xxx-pooler.region.aws.neon.tech/dbname?sslmode=require
ADMIN_API_KEY=довгий-випадковий-рядок
GEMINI_API_KEY=ключ-gemini-api
IP_HASH_SALT=інший-випадковий-рядок
CLOUDINARY_CLOUD_NAME=...
CLOUDINARY_API_KEY=...
CLOUDINARY_API_SECRET=...
```

#### Для frontend (`frontend/.env.local`, зразок — `frontend/env.example`):

```
VITE_API_BASE_URL=http://localhost:8000
```

### 6. Запуск

```bash
# Backend (http://localhost:8000, документація — http://localhost:8000/docs)
cd backend
uvicorn app.main:app --reload

# Frontend (http://localhost:5173)
cd ../frontend
npm run dev
```

### 7. Тести

```bash
cd backend
pip install -r requirements-dev.txt
pytest -v
```

### 8. Розгортання

Репозиторій імпортується у Vercel як два проєкти: `backend` (Python) і `frontend` (Vite). Змінні оточення задаються в Project Settings → Environment Variables; кожен push у гілку `main` розгортає нову версію автоматично.

---

## 🔌 API приклади

| Метод | Шлях | Доступ |
|---|---|---|
| GET | `/health` | публічний |
| GET | `/admin/verify` | адмін (`X-Admin-Key`) |
| GET | `/venues?category=&district=` | публічний |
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
| POST | `/search` | публічний |
| GET | `/search/{venue_id}/similar` | публічний |
| POST | `/analytics/pageview` | публічний |
| GET | `/analytics/stats?period=day\|week\|month\|year` | адмін |

### 🔎 Пошук природною мовою

**POST /search**

```json
{
  "query": "тиха кав'ярня в центрі"
}
```

**Response:**

```json
{
  "results": [
    { "venue_id": 106, "name": "Хюге", "reason": "Затишна кав'ярня в центрі..." },
    { "venue_id": 108, "name": "FLOW Coffee & Tea", "reason": "..." }
  ]
}
```

Ліміт — 10 запитів на хвилину з однієї мережі (далі `429`). Якщо Gemini недоступна — `503`, якщо модель повернула некоректний формат — `502`.

### 📋 Заклади

**GET /venues?category=кав'ярня**

Отримати список закладів (фільтри `category` і `district` необов’язкові).

**POST /venues** (заголовок `X-Admin-Key: <ключ>`)

```json
{
  "name": "Нова кав'ярня",
  "category": "кав'ярня",
  "district": "Центр",
  "tags": ["тихо", "десерти"],
  "description": "Опис закладу",
  "address": "вул. Грушевського, 1",
  "price_level": "$$"
}
```

**PUT /venues/{id}** — оновлення закладу (адмін), **DELETE /venues/{id}** — видалення (адмін, відповідь `204`).

### ⭐ Відгуки

**POST /venues/{id}/reviews**

```json
{
  "author_name": "Олег",
  "rating": 5,
  "comment": "Затишний інтер'єр"
}
```

**Response (201):** відгук разом з `edit_token`, який браузер зберігає для редагування.

```json
{
  "id": 31,
  "venue_id": 12,
  "author_name": "Олег",
  "rating": 5,
  "comment": "Затишний інтер'єр",
  "created_at": "2026-11-20T18:04:11Z",
  "edit_token": "..."
}
```

**PUT /venues/{id}/reviews/{review_id}/mine** (заголовок `X-Edit-Token: <токен>`)

```json
{
  "rating": 4,
  "comment": "Оновлений коментар"
}
```

### 📊 Статистика

**GET /analytics/stats?period=week** (заголовок `X-Admin-Key`)

```json
{
  "total_views": 640,
  "total_visitors": 290,
  "buckets": [ { "date": "2026-11-05T00:00:00+00:00", "views": 91, "visitors": 40 } ]
}
```

### ⚠️ Помилки

Усі помилки повертаються в одному форматі, наприклад:

```json
{ "detail": "Невірний адмін-ключ" }
```

Інтерактивна документація (Swagger UI) доступна за адресою `/docs` під час локальної розробки; у робочому середовищі її вимкнено.

---

## 🤖 ML та RAG (експериментальний модуль)

У теці [`ml/`](ml/README.md) — дослідження даних сайту (EDA), модель з коректною валідацією та **семантичний пошук / RAG** на pgvector:
вектори закладів (Gemini `gemini-embedding-001`, 768 вимірів) → пошук найближчих → за потреби Gemini пояснює вибір лише для знайдених закладів.
Порівняння з поточним підходом («усі заклади в одному промпті») — за точністю, токенами, вартістю й затримкою — у ноутбуці `03_rag_embeddings`.

Новий ендпоінт `GET /search/semantic?q=&k=&mode=retrieve|rag` **вимкнений за замовчуванням** (`SEMANTIC_SEARCH_ENABLED`), відповідає `404`, поки прапор не ввімкнено,
при помилках Gemini (ембединг) або pgvector автоматично переходить на поточний пошук. Якщо недоступна сама БД — `500`, як і в старому `/search`. Деталі, схема та інструкція запуску — у [ml/README.md](ml/README.md).

---

## 🖱️ Інструкція для користувача

1. **Головна сторінка** — https://ternopilcafes.com:
   - пошуковий рядок — описати, що шукаєш, своїми словами, голосом (🎤) або обрати приклад запиту
   - фільтри категорій, кнопка `📍 Поруч зі мною`, перемикач `Список / Карта`
   - кнопки мови (UA/EN) і теми у правому верхньому куті

2. **Картка закладу**:
   - фото, опис, адреса, години роботи, відгуки
   - `Показати схожі заклади` — добірка від LLM
   - `Поділитися` в Telegram / Viber, `На карті`, посилання на Google Maps
   - форма відгуку; свій відгук можна змінити або видалити з того самого браузера

3. **Адмін-панель** — https://ternopilcafes.com/?admin:
   - ввести адмін-ключ; угорі — статистика відвідувань
   - `+ Додати заклад` — форма закладу із завантаженням фото
   - `Редагувати` / `Видалити` біля закладу, `Відгуки` — модерація відгуків
   - `Вийти` — завершити сесію адміністратора

4. **Встановлення на телефон**: меню браузера → «Додати на головний екран».

---

## 📷 Приклади / скриншоти

Головна сторінка

![Головна сторінка](screenshots/home.jpg)

Результати пошуку природною мовою

![Пошук](screenshots/search-results.jpg)

Пріоритет району в запиті

![Район](screenshots/district-priority.jpg)

Мобільна версія

![Мобільна версія](screenshots/mobile.jpg)

Карта закладів

![Карта](screenshots/map.jpg)

Схожі заклади

![Схожі заклади](screenshots/similar-venues.jpg)

Англійська версія

![English](screenshots/english.jpg)

Адмін-панель: форма закладу, модерація відгуків, статистика

![Форма закладу](screenshots/admin-venue-form.jpg)
![Модерація відгуків](screenshots/admin-reviews.jpg)
![Статистика](screenshots/admin-stats.jpg)

Swagger UI (локально) і розгортання на Vercel

![Swagger](screenshots/swagger.jpg)
![Vercel](screenshots/vercel-deployments.jpg)

---

## 🧪 Проблеми і рішення

| Проблема | Рішення |
|---|---|
| Браузер блокував редагування відгуку (preflight CORS) | Додати `X-Edit-Token` до `allow_headers` у CORS |
| Ліміт запитів обнулявся на serverless-екземплярах | Перенести лічильник у PostgreSQL з атомарним `INSERT … ON CONFLICT DO UPDATE` |
| Адмін-ендпоінт пропускав невірний ключ | Додати пропущений `await` перед `check_admin`, тест на `403` |
| Помилка asyncpg з пулом з’єднань Neon | Використати pooled-рядок і `statement_cache_size=0` |
| `503` під час пошуку | Gemini перевантажена або вичерпано ліміт — повторити пізніше |
| `502` під час пошуку | Модель повернула не JSON — сервер відкидає відповідь, повторити запит |
| Однаковий IP для всіх користувачів | Читати реальний IP із заголовка `X-Forwarded-For` |
| Фото зникали з карток | Завантажувати файли в Cloudinary, а не вставляти тимчасові посилання Google |
| `500 Cloudinary не налаштовано` | Задати змінні `CLOUDINARY_*` у `backend/.env` або на Vercel |

---

## 🧾 Використані джерела / література

- FastAPI Documentation — https://fastapi.tiangolo.com/
- Pydantic Documentation — https://docs.pydantic.dev/
- asyncpg Documentation — https://magicstack.github.io/asyncpg/current/
- PostgreSQL Documentation — https://www.postgresql.org/docs/
- Neon Documentation — https://neon.com/docs
- Gemini API Documentation — https://ai.google.dev/gemini-api/docs
- Cloudinary Documentation — https://cloudinary.com/documentation
- Vercel Documentation — https://vercel.com/docs
- React — https://react.dev/, Vite — https://vite.dev/, Tailwind CSS — https://tailwindcss.com/docs
- MDN Web Docs: HTTP, CORS — https://developer.mozilla.org/
- RFC 9110 HTTP Semantics — https://www.rfc-editor.org/rfc/rfc9110
- OWASP Top 10 for LLM Applications — https://owasp.org/www-project-top-10-for-large-language-model-applications/
- pytest Documentation — https://docs.pytest.org/
