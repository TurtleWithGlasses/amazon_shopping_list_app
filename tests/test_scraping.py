"""Reading names, prices and currencies from product pages (small made-up pages)."""
import pytest

from core.currency import normalize_currency
from core.scraping import get_adapter
from core.scraping.generic import _parse_price
from services.stock import IN_STOCK, LIMITED, OUT_OF_STOCK, classify_stock


def parse(url, html):
    adapter = get_adapter(url)
    return adapter._parse(html, adapter.normalize_url(url))


@pytest.mark.parametrize("text, value", [
    ("1.299,00 TL", 1299.0), ("1,299.00", 1299.0), ("5.009", 5009.0), ("12.345.678", 12345678.0),
    ("1,299", 1299.0), ("49,90", 49.9), ("49.9", 49.9), ("₺ 7", 7.0), (12, 12.0),
    ("", None), ("Tükendi", None), (None, None),
])
def test_parse_price(text, value):
    assert _parse_price(text) == value


@pytest.mark.parametrize("label, value", [
    ("TRY", "TL"), ("₺", "TL"), (" usd ", "$"), ("EUR", "€"), ("PLN", "PLN"), ("", ""), (None, ""),
])
def test_normalize_currency(label, value):
    assert normalize_currency(label) == value


@pytest.mark.parametrize("text, value", [
    ("Stokta sadece 3 adet kaldı", (LIMITED, 3)), ("Only 2 left in stock", (LIMITED, 2)),
    ("Stokta var", (IN_STOCK, None)), ("Currently unavailable.", (OUT_OF_STOCK, None)),
    ("Unknown", (None, None)), (None, (None, None)),
])
def test_classify_stock(text, value):
    assert classify_stock(text) == value


def amazon(price, domain="www.amazon.com.tr"):
    return parse(f"https://{domain}/Some-Name/dp/B0ABCDEFGH?tag=x",
                 f'<span id="productTitle"> Kettle </span>{price}')


WIDGET = ('<span class="a-price" data-a-size="xl"><span class="a-price-whole">1.299,</span>'
          '<span class="a-price-fraction">50</span>{}</span>')


@pytest.mark.parametrize("html, domain, price, currency", [
    (WIDGET.format('<span class="a-price-symbol">TL</span>'), "www.amazon.com.tr", 1299.5, "TL"),
    # no symbol: known from the store, except on amazon.com
    (WIDGET.format(""), "www.amazon.com.tr", 1299.5, "TL"),
    (WIDGET.format(""), "amazon.de", 1299.5, "€"),
    (WIDGET.format(""), "www.amazon.com", 1299.5, ""),
    # plain-text prices, in both number styles, also when repeated for screen readers
    ('<b id="priceblock_ourprice">1.299,50 TL</b>', "www.amazon.com.tr", 1299.5, "TL"),
    ('<b id="priceblock_ourprice">$1,299.50</b>', "www.amazon.com", 1299.5, "$"),
    ('<b id="kindle-price"><i>49,90 TL</i><i>49,90 TL</i></b>', "www.amazon.com.tr", 49.9, "TL"),
    ("", "www.amazon.com.tr", None, ""),
])
def test_amazon_price(html, domain, price, currency):
    data = amazon(html, domain)
    assert (data.name, data.price, data.currency) == ("Kettle", price, currency)
    assert data.url == f"https://{domain}/dp/B0ABCDEFGH"


def test_amazon_robot_check():
    data = parse("https://www.amazon.com.tr/dp/B0ABCDEFGH", "<p>Enter the CAPTCHA</p>")
    assert not data.ok and "CAPTCHA" in data.error


def test_generic_reads_structured_data():
    data = parse("https://shop.example/p/1?utm=x", '''
        <script type="application/ld+json">{"@graph": [{"@type": "WebPage"},
          {"@type": ["Product"], "name": "Lamp", "image": ["https://i/1.jpg"], "offers":
            [{"price": "1.250,90", "priceCurrency": "TRY",
              "availability": "https://schema.org/OutOfStock"}]}]}</script>''')
    assert (data.name, data.price, data.currency, data.stock, data.image_url, data.url) == (
        "Lamp", 1250.9, "TRY", "Out of stock", "https://i/1.jpg", "https://shop.example/p/1")


def test_generic_falls_back_to_open_graph_and_reports_empty_pages():
    data = parse("https://shop.example/p/1", '''<meta property="og:title" content="Lamp">
        <meta property="product:price:amount" content="99.90">
        <meta property="product:price:currency" content="TRY">''')
    assert (data.name, data.price, data.currency) == ("Lamp", 99.9, "TRY")
    assert not parse("https://shop.example/p/1", "<p>hello</p>").ok


def test_n11_ignores_recommended_products():
    data = parse("https://www.n11.com/urun/x-1", '''<h1 class="title">Mouse</h1>
        <div class="other"><div class="newPrice"><ins>9,90 TL</ins></div></div>
        <div class="pdpMainInfo"><div class="newPrice"><ins>1.499,00 TL</ins></div></div>
        <script>{"priceFloat": 9.9}</script>''')
    assert (data.name, data.price, data.currency) == ("Mouse", 1499.0, "TL")


@pytest.mark.parametrize("url, html, price, stock", [
    ("https://www.hepsiburada.com/x-p-1", '<h1 data-test-id="title">A</h1>'
     '<div data-test-id="default-price">2.499,00 TL</div><button>Sepete ekle</button>',
     2499.0, "In stock"),
    ("https://www.itopya.com/x", '<h1 class="product-details-title">A</h1>'
     '<div class="product-details__sidebar_newprice">2.499,00 TL</div>', 2499.0, "In stock"),
    ("https://www.sinerji.gen.tr/x", '<div class="pageTitle"><h1>A</h1></div>'
     '<div class="priceWrapper"><b class="price">2.499,00 TL</b></div>Stokta yok',
     2499.0, "Out of stock"),
    ("https://www.incehesap.com/x", '<h1 itemprop="name">A</h1>'
     '<span itemprop="price" content="2499.00"></span>', 2499.0, "In stock"),
    ("https://tr.aliexpress.com/item/1.html", '<h1 data-pl="product-title">A</h1>'
     '<span class="price-default--current--x1">2.499,00TL</span>', 2499.0, None),
])
def test_other_stores(url, html, price, stock):
    data = parse(url, html)
    assert (data.name, data.price, data.currency, data.stock) == ("A", price, "TL", stock)
