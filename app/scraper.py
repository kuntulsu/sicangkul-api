"""OpenSID scraper for Pecangaan Kulon public pages."""
from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

BASE_URL = "https://pecangaankulon.jepara.go.id"
CATEGORIES = {
    "articles": "/", "lapak": "/lapak", "produk_hukum": "/peraturan-desa",
    "informasi_publik": "/informasi-publik", "galeri": "/galeri",
    "pembangunan": "/pembangunan", "apbdes": "/",
}

def parse_lapak(payload: dict) -> list[dict]:
    """Normalize the site's JSON:API /internal_api/lapak/produk response."""
    products = []
    for row in payload.get("data", []):
        a = row.get("attributes") or {}
        category = a.get("kategori") or {}
        seller = a.get("pelapak") or {}
        resident = seller.get("penduduk") or {}
        photos = a.get("foto") or []
        products.append({
            "id": str(row.get("id", "")), "title": a.get("nama", ""), "name": a.get("nama", ""),
            "price": a.get("harga"), "discount_price": a.get("harga_diskon"), "unit": a.get("satuan"),
            "description": a.get("deskripsi", ""), "image_url": photos[0] if photos else None,
            "images": photos, "category": category.get("slug"), "category_id": category.get("id"),
            "seller": resident.get("nama"), "seller_id": seller.get("id"),
            "seller_phone": seller.get("telepon"), "location": {"lat": seller.get("lat"), "lng": seller.get("lng"), "zoom": seller.get("zoom")},
            "purchase_url": a.get("pesan_wa"), "source": f"{BASE_URL}/lapak",
        })
    return products

def parse_lapak_categories(payload: dict) -> list[dict]:
    return [{"id": str(r.get("id")), **(r.get("attributes") or {})} for r in payload.get("data", [])]

def parse_public_information(payload: dict) -> list[dict]:
    items = []
    for row in payload.get("data", []):
        a = row.get("attributes") or {}
        raw = a.get("attr")
        try:
            details = __import__("json").loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            details = raw
        items.append({"id": str(row.get("id", "")), "title": a.get("nama", ""),
                      "year": a.get("tahun"), "category": a.get("kategori"),
                      "uploaded_at": a.get("tgl_upload"), "document_url": a.get("satuan"),
                      "description": a.get("keterangan") or (details.get("uraian") if isinstance(details, dict) else None),
                      "details": details, "published_at": a.get("published_at"),
                      "source": f"{BASE_URL}/informasi-publik"})
    return items

def parse_legal_products(payload: dict) -> list[dict]:
    items = []
    for row in payload.get("data", []):
        a = row.get("attributes") or {}
        items.append({"id": str(row.get("id", "")), "title": a.get("nama", ""), "year": a.get("tahun"),
                      "category": a.get("kategori_dokumen", {}).get("nama") or a.get("kategori"),
                      "document_url": a.get("satuan"), "details": a.get("attr") or {},
                      "source": "/peraturan-desa"})
    return items

def parse_gallery(payload: dict) -> list[dict]:
    items = []
    for row in payload.get("data", []):
        a = row.get("attributes") or {}
        photos = []
        for child in a.get("children") or []:
            image = child.get("url_gambar") or child.get("src_gambar") or child.get("gambar")
            if image and not image.startswith(("http://", "https://", "/")):
                image = "/desa/upload/galeri/" + image
            photos.append({"id": str(child.get("id", "")), "name": child.get("nama"), "image_url": image})
        items.append({"id": str(row.get("id", "")), "title": a.get("nama", ""),
                      "uploaded_at": a.get("tgl_upload"), "cover_image_url": a.get("src_gambar"),
                      "url": a.get("url_detail"), "photos": photos, "photo_count": len(photos),
                      "source": "/galeri"})
    return items

def parse_development(payload: dict) -> list[dict]:
    items = []
    for row in payload.get("data", []):
        a = row.get("attributes") or {}
        items.append({"id": str(row.get("id", "")), "title": a.get("judul", ""), "slug": a.get("slug"),
                      "description": a.get("keterangan"), "location": a.get("lokasi_lengkap") or a.get("lokasi"),
                      "volume": a.get("volume"), "budget_year": a.get("tahun_anggaran"),
                      "budget": a.get("anggaran"), "realized_budget": a.get("realisasi_anggaran"),
                      "funding_sources": a.get("sumber_dana") or [], "benefits": a.get("manfaat"),
                      "duration": a.get("waktu"), "duration_unit": a.get("satuan_waktu"),
                      "status": a.get("status"), "cover_image_url": a.get("foto"),
                      "documentation": [{"id": str(d.get("id", "")), "image_url": d.get("gambar"),
                                        "progress": d.get("persentase"), "description": d.get("keterangan")}
                                       for d in a.get("pembangunan_dokumentasi", [])],
                      "source": "/pembangunan"})
    return items

def parse_apbdes(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    result = []
    for card in soup.select(".apbdesa"):
        title = _text(card.select_one("h3"))
        rows = []
        for group in card.select(".group"):
            label = _text(group.select_one("span.text-sm.font-bold"))
            values = [_text(v) for v in group.select(".text-sm.flex.justify-between span")]
            progress = _text(group.select_one(".progress-value")) or None
            width = (group.select_one(".progress-item") or {}).get("style", "")
            rows.append({"label": label, "actual": values[0] if values else None,
                         "budget": values[1] if len(values) > 1 else None, "progress": progress,
                         "progress_width": width.removeprefix("width:").strip(" ;") or None})
        result.append({"title": title, "year": int(title.split()[1]) if len(title.split()) > 1 and title.split()[1].isdigit() else None,
                       "section": title.rsplit(" ", 1)[-1] if title else None, "items": rows, "source": "/"})
    return result

def parse_article_detail(html: str, url: str) -> dict | None:
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one("article.main-content")
    if not article:
        return None
    title = _text(article.select_one("h1.title"))
    time_node = article.select_one("time")
    metadata = article.select_one('[aria-label="Informasi artikel"]')
    meta_text = _text(metadata)
    image_link = article.select_one('a[data-fancybox="images"]')
    image = image_link.select_one("img") if image_link else article.select_one("img")
    # Metadata and the cover image are outside the editorial body.
    body_nodes = article.select("h1.title ~ p, h1.title ~ h2, h1.title ~ h3, h1.title ~ ul, h1.title ~ ol, h1.title ~ blockquote, h1.title ~ table")
    content_text = "\n\n".join(_text(node) for node in body_nodes if _text(node))
    author = None
    if metadata:
        parts = [n for n in metadata.select("div.inline-flex") if not n.select_one("time")]
        author = next((_text(n) for n in parts if _text(n) and not _text(n).startswith("Dibaca")), None)
    category_link = soup.select_one("main a[href*='/artikel/kategori/']")
    return {"title": title, "url": url, "category": _text(category_link) or None,
            "published_at": time_node.get("datetime") if time_node else None,
            "published_date": _text(time_node) or None, "author": author,
            "views": next((p for p in meta_text.split(" ") if p.isdigit()), None),
            "image_url": image.get("src") if image else (image_link.get("href") if image_link else None),
            "content": content_text, "source": url}


def _text(node):
    return " ".join(node.stripped_strings) if node else ""


def parse_listing(html: str, category: str, page_url: str) -> list[dict]:
    """Parse rendered OpenSID card lists and DataTables HTML tables."""
    soup = BeautifulSoup(html, "html.parser")
    if category == "articles":
        listing = soup.select_one("#article-list")
        if listing:
            soup = listing
    if category in {"produk_hukum", "informasi_publik"}:
        result = []
        for row in soup.select("#tabelData tbody tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) < 3 or "dataTables_empty" in (cells[0].get("class") or []):
                continue
            item = {"title": _text(cells[1]), "category": category, "url": None}
            if category == "produk_hukum":
                item.update(jenis=_text(cells[2]), tahun=_text(cells[3]) if len(cells)>3 else None)
            else:
                item.update(tahun=_text(cells[2]), jenis=_text(cells[3]) if len(cells)>3 else None,
                            tanggal=_text(cells[4]) if len(cells)>4 else None)
            action = cells[-1].select_one("a[href]")
            if action: item["url"] = urljoin(page_url, action["href"])
            result.append(item)
        return result
    if category == "articles":
        cards = soup.select("#article-list article") or soup.select("article.article-wrapper")
        if cards:
            result = []
            for card in cards:
                link = card.select_one('a[href*="/artikel/20"]')
                if not link:
                    continue
                image = card.select_one("img")
                title_node = card.select_one("h2, h3, .article-title")
                title = _text(title_node) or (image.get("alt", "").strip() if image else "") or _text(link)
                if not title:
                    continue
                result.append({"title": title, "url": urljoin(page_url, link["href"]), "category": "articles",
                               "image_url": urljoin(page_url, image.get("src") or image.get("data-src")) if image and (image.get("src") or image.get("data-src")) else None,
                               "description": _text(card)[:500]})
            return result
    if category == "apbdes":
        items=[]
        for heading in soup.select("h1,h2,h3,h4"):
            title=_text(heading)
            if "APBDes" not in title: continue
            block=heading.parent
            items.append({"title":title,"category":"apbdes","details":_text(block)})
        return items
    result=[]; seen=set()
    for a in soup.select("a[href]"):
        href=urljoin(page_url,a.get("href","")); title=_text(a)
        if not title or href in seen or not href.startswith(BASE_URL): continue
        path=href.removeprefix(BASE_URL).split("?")[0]
        valid={"articles": bool(re.match(r"/artikel/\d{4}/",path)), "galeri": bool(re.match(r"/galeri/\d+",path)),
               "lapak": "/lapak/" in path, "pembangunan": "/pembangunan/" in path}.get(category,False)
        if not valid: continue
        seen.add(href); img=a.select_one("img")
        result.append({"title":title,"url":href,"category":category,
                       "image_url":urljoin(page_url,img.get("src")) if img and img.get("src") else None,
                       "description":_text(a.parent)[:500]})
    return result
