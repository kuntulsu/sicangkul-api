from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse, urlencode

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from .scraper import BASE_URL, CATEGORIES, parse_listing, parse_lapak, parse_lapak_categories, parse_public_information, parse_article_detail, parse_legal_products, parse_gallery, parse_development, parse_apbdes

DB_PATH = os.getenv("DATABASE_PATH", "cache.sqlite3")
TTL_SECONDS = 86400
MEDIA_CACHE_DIR = os.getenv(
    "MEDIA_CACHE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "media-cache"),
)
app = FastAPI(title="Pecangaan Kulon Open Data API", version="1.0.0", description="Normalized public content from the official village website. Cache refreshes every 24 hours.")
logger = logging.getLogger(__name__)


def publicize(value, api_base: str = ""):
    """Hide the source host, proxy its assets, and absolutize other relative URLs."""
    if isinstance(value, str):
        if BASE_URL in value and not value.startswith(BASE_URL):
            value = value.replace(BASE_URL, "")
        parsed = urlparse(value)
        path = parsed.path
        official = parsed.netloc == urlparse(BASE_URL).netloc
        if official:
            path = parsed.path
        elif value.startswith("/") and not value.startswith("//"):
            path = parsed.path
        else:
            return value
        if path.startswith(("/storage-desa", "/desa/upload/")):
            source_path = path + (("?" + parsed.query) if parsed.query else "")
            return f"{api_base}/api/v1/media?" + urlencode({"path": source_path})
        if official:
            return api_base + path + (("?" + parsed.query) if parsed.query else "") + (("#" + parsed.fragment) if parsed.fragment else "")
        if value.startswith("/") and not value.startswith("//"):
            return api_base + value
        return value
    if isinstance(value, list):
        return [publicize(item, api_base) for item in value]
    if isinstance(value, dict):
        return {key: publicize(item, api_base) for key, item in value.items()}
    return value


def _media_cache_file(path: str) -> str:
    key = hashlib.sha256(path.encode("utf-8")).hexdigest()
    return os.path.join(MEDIA_CACHE_DIR, key + ".cache")


def _read_media_cache(path: str):
    cache_file = _media_cache_file(path)
    try:
        with open(cache_file, "rb") as cached:
            metadata, separator, content = cached.read().partition(b"\n")
        if not separator:
            return None
        content_type = json.loads(metadata.decode("utf-8"))["content_type"]
        return content, content_type
    except (OSError, KeyError, TypeError, ValueError, UnicodeDecodeError):
        return None


def _write_media_cache(path: str, content: bytes, content_type: str) -> None:
    os.makedirs(MEDIA_CACHE_DIR, exist_ok=True)
    cache_file = _media_cache_file(path)
    payload = json.dumps({"content_type": content_type}).encode("utf-8") + b"\n" + content
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=MEDIA_CACHE_DIR, delete=False) as temporary:
            temp_path = temporary.name
            temporary.write(payload)
        os.replace(temp_path, cache_file)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


@app.get("/api/v1/media", tags=["media"])
async def media(path: str = Query(..., description="Relative source media path returned by this API")):
    if not path.startswith(("/storage-desa", "/desa/upload/")) or ".." in path.split("?")[0].split("/"):
        raise HTTPException(400, "Unsupported media path")
    cached = await asyncio.to_thread(_read_media_cache, path)
    if cached:
        content, content_type = cached
        return Response(content=content, media_type=content_type,
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        }) as client:
            try:
                await client.get(
                    BASE_URL + "/",
                    headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
                )
            except httpx.HTTPError:
                # The asset may still be directly available; continue with the same client.
                pass
            for attempt in range(3):
                upstream = await client.get(BASE_URL + path, headers={"Referer": BASE_URL + "/"})
                if upstream.status_code not in (429, 503) or attempt == 2:
                    break
                retry_after = upstream.headers.get("Retry-After", "")
                try:
                    delay = max(0.0, float(retry_after))
                except ValueError:
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        if retry_at.tzinfo is None:
                            retry_at = retry_at.replace(tzinfo=timezone.utc)
                        delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                    except (TypeError, ValueError, OverflowError):
                        delay = 1.0 * (2 ** attempt)
                await asyncio.sleep(delay)
            upstream.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning(
            "Source media request failed (%s, status=%s)",
            type(exc).__name__,
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else "unavailable",
        )
        raise HTTPException(502, "Source media is unavailable") from exc
    content_type = upstream.headers.get("content-type", "application/octet-stream")
    try:
        await asyncio.to_thread(_write_media_cache, path, upstream.content, content_type)
    except OSError as exc:
        logger.warning("Could not write source media cache (%s)", type(exc).__name__)
    return Response(content=upstream.content, media_type=content_type,
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


def connect():
    db = sqlite3.connect(DB_PATH)
    db.execute("CREATE TABLE IF NOT EXISTS cache (category TEXT PRIMARY KEY, payload TEXT NOT NULL, fetched_at REAL NOT NULL)")
    return db


async def fetch_category(category: str) -> list[dict]:
    with closing(connect()) as db:
        row = db.execute("SELECT payload, fetched_at FROM cache WHERE category=?", (category,)).fetchone()
    if row and time.time() - row[1] < TTL_SECONDS:
        return json.loads(row[0])
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{BASE_URL}/lapak" if category == "lapak" else BASE_URL,
        }) as client:
            if category == "lapak":
                items = []
                number = 1
                while True:
                    response = await client.get(f"{BASE_URL}/internal_api/lapak/produk", params={"page[number]": number, "page[size]": 100})
                    response.raise_for_status()
                    payload = response.json()
                    batch = parse_lapak(payload)
                    items.extend(batch)
                    pages = (payload.get("meta", {}).get("pagination", {}).get("total_pages") or number)
                    if number >= pages or not batch:
                        break
                    number += 1
            elif category == "informasi_publik":
                await client.get(f"{BASE_URL}/informasi-publik")
                csrf = client.cookies.get("sidcsrf", "")
                items = []
                number = 1
                while True:
                    response = await client.post(f"{BASE_URL}/internal_api/informasi-publik", data={
                        "page[size]": 100, "page[number]": number, "filter[search]": "",
                        "sort": "-tgl_upload", "sidcsrf": csrf,
                    }, headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
                    response.raise_for_status()
                    payload = response.json()
                    batch = parse_public_information(payload)
                    items.extend(batch)
                    pages = payload.get("meta", {}).get("pagination", {}).get("total_pages") or number
                    if number >= pages or not batch:
                        break
                    number += 1
            elif category == "produk_hukum":
                await client.get(f"{BASE_URL}/peraturan-desa")
                csrf = client.cookies.get("sidcsrf", "")
                items = []
                number = 1
                while True:
                    response = await client.post(f"{BASE_URL}/internal_api/produk-hukum", data={
                        "page[size]": 100, "page[number]": number, "filter[search]": "",
                        "sort": "-tahun", "sidcsrf": csrf,
                    }, headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})
                    response.raise_for_status()
                    payload = response.json()
                    batch = parse_legal_products(payload)
                    items.extend(batch)
                    pages = payload.get("meta", {}).get("pagination", {}).get("total_pages") or number
                    if number >= pages or not batch: break
                    number += 1
            elif category == "galeri":
                items = []
                number = 1
                while True:
                    response = await client.get(f"{BASE_URL}/internal_api/galeri", params={"sort": "-tgl_upload", "page[number]": number, "page[size]": 100})
                    response.raise_for_status()
                    payload = response.json()
                    batch = parse_gallery(payload)
                    items.extend(batch)
                    pages = payload.get("meta", {}).get("pagination", {}).get("total_pages") or number
                    if number >= pages or not batch: break
                    number += 1
            elif category == "pembangunan":
                response = await client.get(f"{BASE_URL}/internal_api/pembangunan")
                response.raise_for_status()
                items = parse_development(response.json())
            elif category == "apbdes":
                response = await client.get(BASE_URL + "/")
                response.raise_for_status()
                items = parse_apbdes(response.text)
            else:
                url = BASE_URL + CATEGORIES[category]
                response = await client.get(url)
                response.raise_for_status()
                if category == "articles":
                    from bs4 import BeautifulSoup
                    from urllib.parse import urlparse, parse_qs
                    soup = BeautifulSoup(response.text, "html.parser")
                    page_numbers = [1]
                    for link in soup.select("a[href]"):
                        href = link.get("href", "")
                        parsed = urlparse(href)
                        if parsed.path in ("", "/"):
                            value = parse_qs(parsed.query).get("page", [None])[0]
                            if value and value.isdigit(): page_numbers.append(int(value))
                    items = parse_listing(response.text, category, str(response.url))
                    for source_page in range(2, max(page_numbers, default=1) + 1):
                        page_response = await client.get(BASE_URL + "/", params={"page": source_page})
                        page_response.raise_for_status()
                        items.extend(parse_listing(page_response.text, category, str(page_response.url)))
                    unique = {}
                    for item in items: unique[item["url"]] = item
                    items = list(unique.values())
                else:
                    items = parse_listing(response.text, category, str(response.url))
    except httpx.HTTPError as exc:
        if row:
            return json.loads(row[0])
        raise HTTPException(502, f"Source website unavailable: {exc}") from exc
    with closing(connect()) as db:
        db.execute("INSERT INTO cache(category,payload,fetched_at) VALUES(?,?,?) ON CONFLICT(category) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at", (category, json.dumps(items, ensure_ascii=False), time.time()))
        db.commit()
    return items


@app.get("/health", tags=["meta"])
async def health(request: Request):
    return {"status": "ok", "source": str(request.base_url).rstrip("/") + "/"}


@app.get("/api/v1/categories", tags=["meta"])
async def categories(request: Request):
    api_base = str(request.base_url).rstrip("/")
    return {"categories": [{"key": key, "path": f"{api_base}/api/v1/{key}", "source": path} for key, path in CATEGORIES.items()], "cache_ttl_seconds": TTL_SECONDS}


@app.get("/api/v1/lapak/categories", tags=["lapak"])
async def lapak_categories(request: Request, refresh: bool = False):
    api_base = str(request.base_url).rstrip("/")
    key = "lapak_categories"
    with closing(connect()) as db:
        cached = db.execute("SELECT payload,fetched_at FROM cache WHERE category=?", (key,)).fetchone()
    if cached and not refresh and time.time() - cached[1] < TTL_SECONDS:
        return {"data": publicize(json.loads(cached[0]), api_base), "source": "/internal_api/lapak/kategori", "cache_ttl_seconds": TTL_SECONDS}
    try:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36", "X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE_URL}/lapak"}) as client:
            response = await client.get(f"{BASE_URL}/internal_api/lapak/kategori")
            response.raise_for_status()
            items = parse_lapak_categories(response.json())
    except httpx.HTTPError as exc:
        if cached: return {"data": publicize(json.loads(cached[0]), api_base), "source": "/internal_api/lapak/kategori", "cache_ttl_seconds": TTL_SECONDS}
        raise HTTPException(502, "Lapak category source unavailable") from exc
    with closing(connect()) as db:
        db.execute("INSERT INTO cache(category,payload,fetched_at) VALUES(?,?,?) ON CONFLICT(category) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at", (key, json.dumps(items, ensure_ascii=False), time.time())); db.commit()
    return {"data": publicize(items, api_base), "source": "/internal_api/lapak/kategori", "cache_ttl_seconds": TTL_SECONDS}


@app.get("/api/v1/articles/detail", tags=["articles"])
async def article_detail(request: Request, url: str = Query(..., description="Full article URL returned by /api/v1/articles, or an absolute official article URL"), refresh: bool = False):
    api_base = str(request.base_url).rstrip("/")
    parsed = urlparse(url)
    api_origin = urlparse(api_base)
    source_origin = urlparse(BASE_URL)
    # /api/v1/articles returns API-origin absolute URLs. Map those back to the
    # official source so its URL can be passed directly into this endpoint.
    if parsed.scheme == api_origin.scheme and parsed.netloc == api_origin.netloc:
        url = BASE_URL + parsed.path + (("?" + parsed.query) if parsed.query else "")
        parsed = urlparse(url)
    elif not parsed.scheme and not parsed.netloc and url.startswith("/"):
        url = BASE_URL + url
        parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != source_origin.netloc or not parsed.path.startswith("/artikel/"):
        raise HTTPException(400, "url must be a full article URL returned by /api/v1/articles or an official HTTPS article URL")
    key = "article_detail:" + url
    with closing(connect()) as db:
        cached = db.execute("SELECT payload,fetched_at FROM cache WHERE category=?", (key,)).fetchone()
    if cached and not refresh and time.time() - cached[1] < TTL_SECONDS:
        return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}) as client:
            response = await client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        if cached: return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
        raise HTTPException(502, "Article source unavailable") from exc
    item = parse_article_detail(response.text, str(response.url))
    if not item:
        raise HTTPException(404, "Article content was not found")
    with closing(connect()) as db:
        db.execute("INSERT INTO cache(category,payload,fetched_at) VALUES(?,?,?) ON CONFLICT(category) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at", (key, json.dumps(item, ensure_ascii=False), time.time()))
        db.commit()
    return {"data": publicize(item, api_base), "cache_ttl_seconds": TTL_SECONDS}


@app.get("/api/v1/galeri/{gallery_id}", tags=["galeri"])
async def gallery_detail(gallery_id: int, request: Request, refresh: bool = False):
    api_base = str(request.base_url).rstrip("/")
    key = f"gallery_detail:{gallery_id}"
    with closing(connect()) as db:
        cached = db.execute("SELECT payload,fetched_at FROM cache WHERE category=?", (key,)).fetchone()
    if cached and not refresh and time.time() - cached[1] < TTL_SECONDS:
        return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
    albums = await fetch_category("galeri")
    album = next((item for item in albums if item.get("id") == str(gallery_id)), None)
    if not album:
        raise HTTPException(404, "Gallery album was not found")
    try:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", "X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE_URL}/galeri/{gallery_id}"}) as client:
            response = await client.get(f"{BASE_URL}/internal_api/galeri/{gallery_id}", params={"sort": "-tgl_upload", "page[number]": 1, "page[size]": 100})
            response.raise_for_status()
            photos = parse_gallery(response.json())
    except httpx.HTTPError as exc:
        if cached: return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
        raise HTTPException(502, "Gallery source unavailable") from exc
    item = {**album, "photos": [{"id": photo["id"], "name": photo["title"], "image_url": photo["cover_image_url"], "uploaded_at": photo["uploaded_at"]} for photo in photos], "photo_count": len(photos)}
    with closing(connect()) as db:
        db.execute("INSERT INTO cache(category,payload,fetched_at) VALUES(?,?,?) ON CONFLICT(category) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at", (key, json.dumps(item, ensure_ascii=False), time.time())); db.commit()
    return {"data": publicize(item, api_base), "cache_ttl_seconds": TTL_SECONDS}


@app.get("/api/v1/pembangunan/{slug}", tags=["pembangunan"])
async def development_detail(slug: str, request: Request, refresh: bool = False):
    api_base = str(request.base_url).rstrip("/")
    key = f"development_detail:{slug}"
    with closing(connect()) as db:
        cached = db.execute("SELECT payload,fetched_at FROM cache WHERE category=?", (key,)).fetchone()
    if cached and not refresh and time.time() - cached[1] < TTL_SECONDS:
        return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
    try:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", "X-Requested-With": "XMLHttpRequest", "Referer": f"{BASE_URL}/pembangunan/{slug}"}) as client:
            response = await client.get(f"{BASE_URL}/internal_api/pembangunan", params={"filter[slug]": slug})
            response.raise_for_status()
            items = parse_development(response.json())
    except httpx.HTTPError as exc:
        if cached: return {"data": publicize(json.loads(cached[0]), api_base), "cache_ttl_seconds": TTL_SECONDS}
        raise HTTPException(502, "Development source unavailable") from exc
    if not items:
        raise HTTPException(404, "Development project was not found")
    item = items[0]
    with closing(connect()) as db:
        db.execute("INSERT INTO cache(category,payload,fetched_at) VALUES(?,?,?) ON CONFLICT(category) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at", (key, json.dumps(item, ensure_ascii=False), time.time())); db.commit()
    return {"data": publicize(item, api_base), "cache_ttl_seconds": TTL_SECONDS}


async def _list_content(category: str, q: str | None, page: int, page_size: int, category_id: int | None, refresh: bool, api_base: str):
    if refresh:
        with closing(connect()) as db:
            db.execute("DELETE FROM cache WHERE category=?", (category,))
            db.commit()
    items = await fetch_category(category)
    if category == "lapak":
        if category_id is not None:
            items = [item for item in items if item.get("category_id") == category_id]
    if q:
        items = [item for item in items if q.casefold() in json.dumps(item, ensure_ascii=False).casefold()]
    total = len(items)
    start = (page - 1) * page_size
    source = CATEGORIES[category]
    return {"data": publicize(items[start:start + page_size], api_base), "pagination": {"page": page, "page_size": page_size, "total": total, "pages": (total + page_size - 1) // page_size}, "source": source, "cache_ttl_seconds": TTL_SECONDS}


@app.get("/api/v1/articles", tags=["articles"])
async def list_articles(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("articles", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/lapak", tags=["lapak"])
async def list_lapak(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), category_id: int | None = Query(None, description="Lapak upstream category ID"), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("lapak", q, page, page_size, category_id, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/produk_hukum", tags=["produk_hukum"])
async def list_produk_hukum(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("produk_hukum", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/informasi_publik", tags=["informasi_publik"])
async def list_informasi_publik(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("informasi_publik", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/galeri", tags=["galeri"])
async def list_galeri(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("galeri", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/pembangunan", tags=["pembangunan"])
async def list_pembangunan(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("pembangunan", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))


@app.get("/api/v1/apbdes", tags=["apbdes"])
async def list_apbdes(request: Request, q: str | None = Query(None, description="Case-insensitive search across item fields"), page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), refresh: bool = Query(False, description="Force refresh the 24-hour cache")):
    return await _list_content("apbdes", q, page, page_size, None, refresh, str(request.base_url).rstrip("/"))
