"""Turn a product page into offers: JSON-LD first, then store-specific HTML selectors."""
import json
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup


@dataclass
class Offer:
    price: float | None
    list_price: float | None  # the store's crossed-out "was" price, if shown
    currency: str
    stock: str  # in_stock | sold_out | preorder | unknown
    seller: str
    condition: str  # new | open_box | refurbished | used
    source: str  # where the price came from: json-ld | html | decodo-parser


class ParseError(Exception):
    pass


# CSS selectors per store, tried in order. Stores change markup, so check these
# against a saved page (python tracker.py --save-html pages/) when a store breaks.
# Newegg and Best Buy have no usable selectors: their parsers read embedded JSON instead.
STORE_SELECTORS = {
    "Amazon": {  # only used with --fetcher direct; the Decodo path uses the amazon_pricing template
        "price": ["#corePrice_feature_div .a-offscreen", "#corePriceDisplay_desktop_feature_div .a-offscreen"],
        "list_price": ["#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen"],
        "stock": ["#availability"],
        "seller": ["#sellerProfileTriggerId", "#merchantInfoFeature_feature_div .offer-display-feature-text"],
    },
    "Micro Center": {
        "price": ["#pricing", ".big-price"],
        "list_price": [".standardDiscount strike"],
        "stock": [".inventory"],  # "25+ NEW IN STOCK at Phoenix Store" once ?storeid= is set
        "seller": [],
    },
    "B&H Photo": {
        "price": ['[data-selenium="pricingPrice"]'],
        "list_price": ['[data-selenium="strikeThroughPrice"]'],
        "stock": ['[data-selenium="stockStatus"]'],
        "seller": [],
    },
}

BLOCK_MARKERS = ("captcha", "access denied", "are you a robot", "press & hold", "verify you are a human")


def parse_offers(store: str, raw) -> list[Offer]:
    if isinstance(raw, dict):  # Amazon offers already parsed by Decodo's amazon_pricing template
        return parse_amazon_pricing(raw)

    if store in EMBEDDED_JSON_PARSERS:
        offers = EMBEDDED_JSON_PARSERS[store](raw)
        if offers:
            return offers

    soup = BeautifulSoup(raw, "html.parser")
    offers = offers_from_json_ld(soup, default_seller=store)
    html_offer = offer_from_html(soup, store)

    if offers:
        # JSON-LD rarely carries the "was" price or the store's own stock wording: fill gaps from HTML.
        main = offers[0]
        if html_offer:
            main.list_price = main.list_price or html_offer.list_price
            if html_offer.stock != "unknown":
                main.stock = html_offer.stock
            if html_offer.seller != store:
                main.seller = html_offer.seller
    elif html_offer and html_offer.price is not None:
        offers = [html_offer]

    if not offers:
        text = soup.get_text(" ", strip=True).lower()[:5000]
        if any(marker in text for marker in BLOCK_MARKERS):
            raise ParseError(f"{store} returned a bot check page")
        raise ParseError(f"No price found on the {store} page")
    return offers


# --- Structured data -------------------------------------------------------

def json_ld_products(soup: BeautifulSoup) -> list[dict]:
    products = []
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "", strict=False)
        except json.JSONDecodeError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                types = node.get("@type")
                types = types if isinstance(types, list) else [types]
                if "Product" in types or "ProductGroup" in types:
                    products.append(node)
                stack.extend(node.get("@graph", []))
                stack.extend(node.get("hasVariant", []))
    return products


def offers_from_json_ld(soup: BeautifulSoup, default_seller: str) -> list[Offer]:
    offers = []
    for product in json_ld_products(soup):
        raw_offers = product.get("offers") or []
        if isinstance(raw_offers, dict):
            raw_offers = raw_offers.get("offers") or [raw_offers]  # AggregateOffer or single Offer
        for item in raw_offers:
            spec = item.get("priceSpecification") or {}
            if isinstance(spec, list):
                spec = spec[0] if spec else {}
            price = parse_price(item.get("price") or item.get("lowPrice") or spec.get("price"))
            if price is None:
                continue
            seller = item.get("seller") or {}
            offers.append(Offer(
                price=price,
                list_price=None,
                currency=item.get("priceCurrency") or spec.get("priceCurrency") or "USD",
                stock=normalize_stock(item.get("availability")),
                seller=(seller.get("name") if isinstance(seller, dict) else str(seller)) or default_seller,
                condition=normalize_condition(item.get("itemCondition")),
                source="json-ld",
            ))
    return offers


# --- Embedded JSON (pages without Product JSON-LD) ---------------------------

def offers_from_newegg(html: str) -> list[Offer]:
    """Newegg puts the buy-box listing in window.__initialState__.ItemDetail."""
    match = re.search(r"window\.__initialState__\s*=\s*", html)
    if not match:
        return []
    state, _ = json.JSONDecoder().raw_decode(html, match.end())
    item = state.get("ItemDetail") or {}
    price = parse_price(item.get("FinalPrice"))
    if price is None:
        return []
    was = parse_price(item.get("OriginalUnitPrice"))
    if item.get("PreorderType"):
        stock = "preorder"
    else:
        stock = "in_stock" if item.get("Instock") else "sold_out"
    seller = (item.get("Seller") or {}).get("SellerName") or "Newegg"  # empty seller = sold by Newegg
    return [Offer(price, was if was and was > price else None, "USD", stock, seller, "new", "embedded-json")]


def offers_from_bestbuy(html: str) -> list[Offer]:
    """Best Buy streams product data as GraphQL chunks: {"type":"next","value":{"data":{"productBySkuId":...}}}."""
    decoder, product, page_sku = json.JSONDecoder(), {}, None
    for match in re.finditer(r'\{"type":"next","value":', html):
        try:
            chunk, _ = decoder.raw_decode(html, match.start())
        except ValueError:
            continue
        data = ((chunk.get("value") or {}).get("data") or {}).get("productBySkuId")
        if not isinstance(data, dict):
            continue
        page_sku = page_sku or data.get("skuId")  # the page's own SKU streams first
        if data.get("skuId", page_sku) != page_sku:
            continue  # related products on the same page
        deep_merge(product, data)

    price = parse_price((product.get("price") or {}).get("customerPrice"))
    if price is None:
        return []
    button = ((product.get("fulfillmentOptions") or {}).get("buttonStates") or [{}])[0]
    seller = product.get("seller") or {}
    # 1P = sold by Best Buy, 3P = Best Buy Marketplace seller (the page only exposes the seller ID)
    seller_name = "Best Buy" if seller.get("classification") == "1P" else f"Marketplace seller {seller.get('id', '?')}"
    condition = "open box" if product.get("openBoxCondition") else button.get("condition")
    return [Offer(price, None, "USD", normalize_stock(button.get("buttonState")), seller_name,
                  normalize_condition(condition), "embedded-json")]


def deep_merge(target: dict, source: dict):
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            deep_merge(target[key], value)
        elif value is not None:
            target[key] = value


EMBEDDED_JSON_PARSERS = {"Newegg": offers_from_newegg, "Best Buy": offers_from_bestbuy}


# --- Visible HTML ----------------------------------------------------------

def offer_from_html(soup: BeautifulSoup, store: str) -> Offer | None:
    selectors = STORE_SELECTORS.get(store)
    if not selectors:
        return None

    def first_text(keys):
        for css in selectors.get(keys, []):
            el = soup.select_one(css)
            if el:
                # Some stores keep the value in an attribute (content="1229.99").
                return el.get("content") or el.get("data-price") or el.get_text(" ", strip=True)
        return None

    return Offer(
        price=parse_price(first_text("price")),
        list_price=parse_price(first_text("list_price")),
        currency="USD",
        stock=normalize_stock(first_text("stock")),
        seller=first_text("seller") or store,
        condition="new",
        source="html",
    )


# --- Decodo parsed output --------------------------------------------------

def parse_amazon_pricing(data: dict) -> list[Offer]:
    offers = []
    for item in data.get("pricing") or []:
        price = parse_price(item.get("price"))
        if not price:  # the parser returns 0 when Amazon hides the price
            continue
        offers.append(Offer(
            price=price,
            list_price=None,
            currency=item.get("currency") or "USD",
            stock="in_stock",  # Amazon only lists offers you can buy
            seller=item.get("seller") or "Amazon",
            condition=normalize_condition(item.get("condition")),
            source="decodo-parser",
        ))
    if not offers:  # no offers at all means nobody is selling it right now
        offers.append(Offer(None, None, "USD", "sold_out", "Amazon", "new", "decodo-parser"))
    return offers


# --- Normalization ---------------------------------------------------------

def parse_price(value) -> float | None:
    """'$1,229.99' -> 1229.99. Keeps the number, drops symbols and thousands separators."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"\s+", "", str(value))  # Newegg splits "$1,399" and ".99" into separate tags
    match = re.search(r"\d[\d,]*(?:\.\d{1,2})?", text)
    return float(match.group().replace(",", "")) if match else None


def normalize_stock(value) -> str:
    """Map each store's wording (and schema.org URLs) to in_stock, sold_out, preorder or unknown."""
    text = str(value or "").lower().replace("_", " ")  # Best Buy uses SOLD_OUT, ADD_TO_CART
    if not text:
        return "unknown"
    if any(w in text for w in ("preorder", "pre-order", "pre order", "coming soon", "presale")):
        return "preorder"
    if any(w in text for w in ("out of stock", "outofstock", "sold out", "soldout", "unavailable", "not available",
                               "discontinued", "backorder", "back-order", "special order")):
        return "sold_out"
    if any(w in text for w in ("in stock", "instock", "instoreonly", "add to cart", "limitedavailability",
                               "available")):
        return "in_stock"
    return "unknown"


def normalize_condition(value) -> str:
    text = str(value or "new").lower()
    if "open" in text and "box" in text:
        return "open_box"
    if "refurb" in text or "renewed" in text:
        return "refurbished"
    if "used" in text:
        return "used"
    return "new"
