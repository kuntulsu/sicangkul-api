import pytest

from app import main
from app.scraper import parse_listing, parse_lapak, parse_lapak_categories, parse_article_detail, parse_public_information, parse_legal_products, parse_gallery, parse_development, parse_apbdes


def run_without_io(coroutine):
    """Run a route coroutine to completion when its mocked dependencies do no I/O."""
    try:
        coroutine.send(None)
    except StopIteration as result:
        return result.value
    raise AssertionError("route unexpectedly performed asynchronous I/O")


def test_parser_extracts_article_and_image():
    html = '<article><a href="/artikel/2026/01/01/contoh"><img src="/img/a.jpg">Contoh berita</a></article>'
    rows = parse_listing(html, "articles", "https://pecangaankulon.jepara.go.id/artikel")
    assert rows[0]["title"] == "Contoh berita"
    assert rows[0]["url"].endswith("/artikel/2026/01/01/contoh")
    assert rows[0]["image_url"].endswith("/img/a.jpg")


def test_article_parser_ignores_non_listing_sidebar_links():
    html = '<a href="/artikel/2020/01/01/sidebar">Sidebar</a><section id="article-list"><a href="/artikel/2026/12/01/news">News</a></section>'
    rows = parse_listing(html, "articles", "https://pecangaankulon.jepara.go.id/")
    assert [row["title"] for row in rows] == ["News"]


def test_article_detail_parser_extracts_body_and_metadata():
    html = '<main><a href="/artikel/kategori/berita-desa">Berita Desa</a><article class="main-content"><h1 class="title">News title</h1><div aria-label="Informasi artikel"><div class="inline-flex"><time datetime="01-01-2026">1 Januari 2026</time></div><div class="inline-flex">Editor</div></div><a data-fancybox="images" href="/cover.jpg"><img src="/cover.jpg"></a><p>Article body.</p></article></main>'
    row = parse_article_detail(html, "https://pecangaankulon.jepara.go.id/artikel/2026/01/01/news")
    assert row["title"] == "News title"
    assert row["author"] == "Editor"
    assert row["content"] == "Article body."
    assert row["image_url"].endswith("/cover.jpg")


def test_lapak_json_api_normalization():
    payload = {"data": [{"type": "lapak-produk", "id": "3", "attributes": {
        "nama": "Nila Marinasi", "harga": 42000, "satuan": "kg", "deskripsi": "Siap goreng",
        "foto": ["https://example.test/photo.webp"], "pesan_wa": "https://wa.test/buy",
        "kategori": {"id": 2, "slug": "makanan"},
        "pelapak": {"id": 9, "telepon": "000", "lat": "-6", "lng": "110", "penduduk": {"nama": "Seller"}},
    }}]}
    row = parse_lapak(payload)[0]
    assert (row["id"], row["name"], row["price"], row["unit"]) == ("3", "Nila Marinasi", 42000, "kg")
    assert row["seller"] == "Seller" and row["category_id"] == 2


def test_lapak_categories_normalization():
    assert parse_lapak_categories({"data": [{"id": "3", "attributes": {"kategori": "Minuman", "slug": "minuman"}}]}) == [
        {"id": "3", "kategori": "Minuman", "slug": "minuman"}
    ]


def test_public_information_normalization():
    payload = {"data": [{"id": "29", "attributes": {
        "nama": "DIP", "tahun": 2026, "kategori": "Informasi Serta-merta",
        "tgl_upload": "22 November 2026 14:23:31", "satuan": "https://example.test/file.pdf",
        "attr": '{"uraian":"Daftar informasi"}', "keterangan": None,
    }}]}
    item = parse_public_information(payload)[0]
    assert item["title"] == "DIP" and item["year"] == 2026
    assert item["description"] == "Daftar informasi"
    assert item["document_url"].endswith("file.pdf")


def test_legal_product_normalization():
    item = parse_legal_products({"data": [{"id": "2", "attributes": {"nama": "Perdes", "tahun": 2022,
        "kategori_dokumen": {"nama": "Peraturan"}, "satuan": "/file.pdf", "attr": {"nomor": "2"}}}]})[0]
    assert item["title"] == "Perdes" and item["category"] == "Peraturan" and item["details"]["nomor"] == "2"


def test_gallery_and_development_normalization():
    gallery = parse_gallery({"data": [{"id": "7", "attributes": {"nama": "Kegiatan", "children": [{"id": 8, "gambar": "photo.jpg"}]}}]})[0]
    assert gallery["photo_count"] == 1 and gallery["photos"][0]["image_url"] == "/desa/upload/galeri/photo.jpg"
    project = parse_development({"data": [{"id": "1", "attributes": {"judul": "Jalan", "anggaran": 100, "pembangunan_dokumentasi": [{"gambar": "/progress.jpg", "persentase": "50%"}]}}]})[0]
    assert project["title"] == "Jalan" and project["documentation"][0]["progress"] == "50%"


def test_apbdes_normalization():
    rows = parse_apbdes('<div class="apbdesa"><h3>APBDes 2026 Pendapatan</h3><div class="group"><span class="text-sm font-bold">Dana Desa</span><div class="text-sm flex justify-between"><span>Rp 100</span><span>Rp 120</span></div><div class="progress"><div class="progress-item" style="width:80%"><span class="progress-value">80%</span></div></div></div></div>')
    assert rows[0]["year"] == 2026 and rows[0]["items"][0]["progress"] == "80%"


def test_publicize_proxies_official_media_url():
    url = main.publicize("https://pecangaankulon.jepara.go.id/storage-desa?path=file.pdf&signature=abc", "https://api.example.test")
    assert url.startswith("https://api.example.test/api/v1/media?path=")
    assert "pecangaankulon.jepara.go.id" not in url


def test_publicize_preserves_absolute_official_urls():
    url = "https://pecangaankulon.jepara.go.id/storage-desa?path=file.pdf&signature=abc"
    assert main.publicize(url) == "/storage-desa?path=file.pdf&signature=abc"


def test_publicize_preserves_external_absolute_urls():
    url = "https://example.test/files/document.pdf?download=1"
    assert main.publicize(url) == url


@pytest.fixture
def fake_content(monkeypatch):
    async def fake_fetch(category):
        return [{"title": "Berita A", "url": "https://example.test/a", "image_url": None, "category": category}, {"title": "Berita B", "url": "https://example.test/b", "image_url": None, "category": category}]
    monkeypatch.setattr(main, "fetch_category", fake_fetch)


def test_categories_documented():
    result = run_without_io(main.categories())
    assert "produk_hukum" in {row["key"] for row in result["categories"]}


def test_list_search_and_pagination(fake_content):
    result = run_without_io(main._list_content(category="articles", q="berita b", page=1, page_size=1, category_id=None, refresh=False, api_base="https://api.example.test"))
    assert result["pagination"]["total"] == 1
    assert result["data"][0]["title"] == "Berita B"


def test_invalid_pagination_rejected():
    operation = main.app.openapi()["paths"]["/api/v1/articles"]["get"]
    page_parameter = next(parameter for parameter in operation["parameters"] if parameter["name"] == "page")
    assert page_parameter["schema"]["minimum"] == 1
