"""Fetch product pages through the Decodo Web Data API, or directly with requests/Playwright."""
import os
import time

import requests

DECODO_URL = "https://data.decodo.com/v1/scrape"
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


class FetchError(Exception):
    pass


def fetch_page(page: dict, fetcher: str = "decodo"):
    """Return the page HTML (str), or parsed offers (dict) for Amazon via Decodo."""
    if fetcher == "decodo":
        return fetch_with_decodo(page)
    if page.get("render"):
        return fetch_with_playwright(page["url"])
    return fetch_with_requests(page["url"])


# --- Decodo Web Data API ---------------------------------------------------

def fetch_with_decodo(page: dict):
    if page["store"] == "Amazon" and page.get("asin"):
        # The amazon_pricing template returns every seller's offer, already parsed.
        payload = {"target": "amazon_pricing", "query": page["asin"], "parse": True}
    else:
        payload = {"url": page["url"], "geo": "United States"}
        if page.get("render"):
            payload["headless"] = "html"  # render JavaScript before returning the HTML
    return decodo_scrape(payload)


RETRYABLE = {500, 502, 503, 524, 613}  # Decodo doesn't bill 500, 524 and 613


def decodo_scrape(payload: dict, timeout: int = 180, attempts: int = 2):
    api_key = os.getenv("DECODO_API_KEY")
    if not api_key:
        raise FetchError("DECODO_API_KEY is empty. Add your key to .env")

    for attempt in range(1, attempts + 1):
        response = requests.post(
            DECODO_URL,
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout,
        )
        data = response.json() if response.status_code == 200 else {}
        # A failed task still comes back as HTTP 200, with "status": "failed" in the body.
        code = data.get("status_code") if data.get("status") == "failed" else response.status_code
        if code == 200:
            break
        if code not in RETRYABLE or attempt == attempts:
            detail = data.get("message") or response.text[:300]
            raise FetchError(f"Decodo could not scrape the page ({code}) after {attempt} attempt(s): {detail}")
        time.sleep(5)

    result = data.get("results") or {}
    if isinstance(result, list):
        result = result[0] if result else {}
    status = result.get("status_code")
    if status and status not in (200, 12000):
        raise FetchError(f"Target returned status {status}")
    content = result.get("content", result)
    if isinstance(content, dict) and "results" in content:  # parsed template output
        content = content["results"]
    return content


# --- Direct fetching (fine for a few checks a day, blocked fast at scale) ----

def fetch_with_requests(url: str, timeout: int = 30) -> str:
    response = requests.get(url, headers=BROWSER_HEADERS, timeout=timeout)
    if response.status_code != 200:
        raise FetchError(f"{url} returned HTTP {response.status_code}")
    return response.text


def fetch_with_playwright(url: str, timeout_ms: int = 45_000) -> str:
    """For stores that render the price with JavaScript. pip install playwright && playwright install chromium"""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(user_agent=BROWSER_HEADERS["User-Agent"], locale="en-US")
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeout:
            pass  # busy pages never go idle; the price is usually there by now
        html = page.content()
        browser.close()
    return html
