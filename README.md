# Pecangaan Kulon API

FastAPI adapter for public content on the official OpenSID village website.

Run with `python -m pip install -r requirements.txt` then `uvicorn app.main:app --reload`. Open `/docs` for interactive OpenAPI docs. Data is cached in SQLite for 24 hours; if refresh fails, the last cached copy is served.

Endpoints: `GET /api/v1/categories`, `GET /api/v1/articles`, `GET /api/v1/lapak`, `GET /api/v1/produk_hukum`, `GET /api/v1/informasi_publik`, `GET /api/v1/galeri`, `GET /api/v1/pembangunan`, and `GET /api/v1/apbdes`. Each content collection has its own endpoint. Lists return `{data, pagination, source, cache_ttl_seconds}` and support `q`, `page`, and `page_size`. Lapak uses the site's JSON API at `/internal_api/lapak/produk`, includes product, seller, category, image and WhatsApp fields, and supports `category_id`. `GET /api/v1/lapak/categories` returns Lapak filter options. Append `refresh=true` to force a cache refresh.

Detail endpoints: `GET /api/v1/articles/detail?url=<full URL returned by /api/v1/articles>`, `GET /api/v1/galeri/{album_id}`, and `GET /api/v1/pembangunan/{slug}`. Article detail also accepts an absolute official article URL. Detail records are cached for 24 hours and accept `refresh=true`.

Run tests with `pytest`.

## Run with Docker

Build and start the API with `docker compose up --build`. Open `http://localhost:8000/docs` for the interactive API docs. Docker Compose keeps the SQLite cache in a named volume across container restarts. Stop the service with `docker compose down`.
