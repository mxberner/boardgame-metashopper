import argparse
import csv
import hashlib
import html
import json
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib import error, parse, request, robotparser


STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "board", "by", "for",
    "from", "game", "games", "in", "is", "it", "of", "on", "or", "the",
    "to", "with",
}


@dataclass
class LinkCandidate:
    store: str
    url: str
    text: str
    score: float


@dataclass
class Offer:
    store: str
    title: str
    price: float
    link: str
    availability: str
    score: float
    source: str


class StorefrontParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.meta = {}
        self.scripts = []
        self.text_parts = []
        self.heading_parts = []
        self.current_link = None
        self.current_script = None
        self.current_heading = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.current_link = {"href": attrs["href"], "text": []}
        elif tag == "meta":
            key = attrs.get("property") or attrs.get("name") or attrs.get("itemprop")
            value = attrs.get("content")
            if key and value:
                self.meta[key.lower()] = html.unescape(value.strip())
        elif tag == "script":
            script_type = attrs.get("type", "").lower()
            if "ld+json" in script_type:
                self.current_script = []
        elif tag in ("h1", "h2"):
            self.current_heading = []

    def handle_endtag(self, tag):
        if tag == "a" and self.current_link is not None:
            text = clean_text(" ".join(self.current_link["text"]))
            self.links.append((self.current_link["href"], text))
            self.current_link = None
        elif tag == "script" and self.current_script is not None:
            self.scripts.append(" ".join(self.current_script))
            self.current_script = None
        elif tag in ("h1", "h2") and self.current_heading is not None:
            text = clean_text(" ".join(self.current_heading))
            if text:
                self.heading_parts.append(text)
            self.current_heading = None

    def handle_data(self, data):
        if self.current_link is not None:
            self.current_link["text"].append(data)
        if self.current_script is not None:
            self.current_script.append(data)
        if self.current_heading is not None:
            self.current_heading.append(data)

        text = data.strip()
        if text:
            self.text_parts.append(text)


def clean_text(text):
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


def tokenize(text):
    return [
        token
        for token in re.findall(r"[a-z0-9]+", text.lower())
        if token not in STOPWORDS
    ]


def cosine_similarity(text1, text2):
    vec1 = Counter(tokenize(text1))
    vec2 = Counter(tokenize(text2))
    if not vec1 or not vec2:
        return 0.0

    keys = set(vec1) | set(vec2)
    dot = sum(vec1.get(k, 0) * vec2.get(k, 0) for k in keys)
    norm1 = sum(v * v for v in vec1.values()) ** 0.5
    norm2 = sum(v * v for v in vec2.values()) ** 0.5
    return dot / (norm1 * norm2)


def comparable_title(title):
    title = title.split("|", 1)[0]
    title = re.sub(r"\([^)]*\)", " ", title)
    title = re.sub(r"\b(?:revised|second|2nd|edition|includes?|pack)\b", " ", title, flags=re.I)
    return clean_text(title)


def title_score(query, title):
    return max(
        cosine_similarity(query, title),
        cosine_similarity(query, comparable_title(title)),
    )


def parse_price(text):
    if not text:
        return None
    match = re.search(r"(?:US\s*)?\$?\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]{2})?)", text)
    if not match:
        return None
    return float(match.group(1).replace(",", ""))


def format_price(price):
    return f"${price:.2f}"


def load_config(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def cache_path(cache_dir, url):
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return os.path.join(cache_dir, digest + ".html")


def user_agent(config):
    return config.get(
        "user_agent",
        "MetaShopperBoardGameCourseProject/1.0 (+single-request educational crawler)",
    )


def robots_url_for(url):
    parts = parse.urlsplit(url)
    return parse.urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))


def read_cached_robots(robots_url, config):
    cache_dir = config.get("cache_dir", ".cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = cache_path(cache_dir, robots_url + "#robots")
    max_age = config.get("robots_cache_max_age_seconds", 86400)

    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        with open(path, encoding="utf-8") as f:
            return f.read()

    req = request.Request(robots_url, headers={"User-Agent": user_agent(config)})
    try:
        with request.urlopen(req, timeout=config.get("timeout_seconds", 12)) as res:
            charset = res.headers.get_content_charset() or "utf-8"
            text = res.read().decode(charset, errors="ignore")
    except error.HTTPError as e:
        if e.code == 404:
            text = ""
        else:
            raise

    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return text


def can_fetch_url(url, config):
    if not config.get("respect_robots_txt", True):
        return True

    robots_url = robots_url_for(url)
    try:
        robots_text = read_cached_robots(robots_url, config)
    except (error.URLError, TimeoutError, OSError) as e:
        if config.get("allow_if_robots_unavailable", True):
            print(f"warning: could not read {robots_url}: {e}; proceeding", file=sys.stderr)
            return True
        print(f"warning: could not read {robots_url}: {e}; skipping {url}", file=sys.stderr)
        return False

    parser = robotparser.RobotFileParser()
    parser.set_url(robots_url)
    parser.parse(robots_text.splitlines())
    return parser.can_fetch(user_agent(config), url)


def read_cached_url(url, config, offline=False):
    cache_dir = config.get("cache_dir", ".cache")
    os.makedirs(cache_dir, exist_ok=True)
    path = cache_path(cache_dir, url)

    if offline:
        if not os.path.exists(path):
            raise FileNotFoundError(f"no cached copy for {url}")
        with open(path, encoding="utf-8") as f:
            return f.read()

    if not can_fetch_url(url, config):
        raise PermissionError(f"robots.txt disallows {url}")

    max_age = config.get("cache_max_age_seconds", 86400)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age:
        with open(path, encoding="utf-8") as f:
            return f.read()

    headers = {
        "User-Agent": user_agent(config),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    req = request.Request(url, headers=headers)
    with request.urlopen(req, timeout=config.get("timeout_seconds", 12)) as res:
        charset = res.headers.get_content_charset() or "utf-8"
        text = res.read().decode(charset, errors="ignore")

    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return text


def read_fixture(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_html(page_html):
    parser = StorefrontParser()
    parser.feed(page_html)
    return parser


def format_search_url(template, query):
    return template.format(q=parse.quote_plus(query))


def slugify_query(query):
    return "-".join(tokenize(query))


def link_allowed(url, store):
    patterns = store.get("product_url_patterns", [])
    if not patterns:
        return True
    return any(re.search(pattern, url) for pattern in patterns)


def find_product_links(store, query, search_html, search_url, limit):
    parser = parse_html(search_html)
    candidates = []
    seen = set()

    for href, text in parser.links:
        if not href:
            continue
        url = parse.urljoin(search_url, href)
        if url in seen or not link_allowed(url, store):
            continue
        score = cosine_similarity(query, text + " " + url)
        if score < store.get("min_link_score", 0.15):
            continue
        seen.add(url)
        candidates.append(LinkCandidate(store["name"], url, text or url, score))

    candidates.sort(key=lambda item: (-item.score, item.url))
    return candidates[:limit]


def flatten_jsonld(value):
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(flatten_jsonld(item))
        return out
    if isinstance(value, dict):
        graph = value.get("@graph")
        if graph:
            return flatten_jsonld(graph)
        return [value]
    return []


def jsonld_products(parser):
    products = []
    for script in parser.scripts:
        try:
            data = json.loads(script)
        except json.JSONDecodeError:
            continue

        for item in flatten_jsonld(data):
            item_type = item.get("@type", "")
            if isinstance(item_type, list):
                item_types = {str(t).lower() for t in item_type}
            else:
                item_types = {str(item_type).lower()}
            if "product" in item_types:
                products.append(item)
    return products


def price_from_jsonld(product):
    offers = product.get("offers", {})
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if not isinstance(offers, dict):
        return None
    price = offers.get("price") or offers.get("lowPrice")
    if price is None:
        return None
    try:
        return float(str(price).replace(",", ""))
    except ValueError:
        return parse_price(str(price))


def availability_from_jsonld(product):
    offers = product.get("offers", {})
    if isinstance(offers, list) and offers:
        offers = offers[0]
    if not isinstance(offers, dict):
        return ""
    availability = str(offers.get("availability", ""))
    if "/" in availability:
        availability = availability.rsplit("/", 1)[-1]
    return availability


def title_from_page(parser):
    for key in ("og:title", "twitter:title", "title", "name"):
        if parser.meta.get(key):
            return parser.meta[key]
    for heading in parser.heading_parts:
        if len(heading) > 2:
            return heading
    return ""


def price_from_page(parser, page_text):
    for key in ("product:price:amount", "og:price:amount", "price"):
        price = parse_price(parser.meta.get(key, ""))
        if price is not None:
            return price

    preferred_patterns = [
        r'"price"\s*:\s*"?\$?([0-9]+(?:\.[0-9]{2})?)',
        r"(?:Sale\s+Price|Our\s+Price|New\s+Price|Now)\s*:?\s*\$?\s*([0-9]+(?:\.[0-9]{2})?)",
    ]
    for pattern in preferred_patterns:
        prices = [float(match.replace(",", "")) for match in re.findall(pattern, page_text, re.I)]
        if prices:
            return min(prices)

    prices = []
    for match in re.finditer(r"\$\s*([0-9]+(?:\.[0-9]{2})?)", page_text):
        context = page_text[max(0, match.start() - 20):match.start()].lower()
        if "save" in context or "was" in context or "msrp" in context:
            continue
        prices.append(float(match.group(1)))
    if prices:
        return min(prices)
    return None


def scrape_product_page(store, query, product_url, product_html):
    parser = parse_html(product_html)
    page_text = clean_text(" ".join(parser.text_parts))

    best = None
    for product in jsonld_products(parser):
        title = clean_text(product.get("name", ""))
        price = price_from_jsonld(product)
        if title and price is not None:
            link = parser.meta.get("og:url") or product.get("url") or product_url
            link = parse.urljoin(store["base_url"], link)
            if parse.urlsplit(link).path in ("", "/"):
                link = product_url
            page_price = price_from_page(parser, page_text)
            if page_price is not None:
                price = min(price, page_price)
            best = Offer(
                store=store["name"],
                title=title,
                price=price,
                link=link,
                availability=availability_from_jsonld(product),
                score=title_score(query, title),
                source="json-ld",
            )
            break

    if best is None:
        title = title_from_page(parser)
        price = price_from_page(parser, page_text)
        if not title or price is None:
            return None
        best = Offer(
            store=store["name"],
            title=title,
            price=price,
            link=product_url,
            availability=availability_from_jsonld({}) or infer_availability(page_text),
            score=title_score(query, title),
            source="html",
        )

    if best.score < store.get("min_product_score", 0.25):
        return None
    return best


def direct_product_urls(store, query):
    urls = []
    normalized_query = normalize_title(query)
    direct_products = store.get("direct_products", {})
    for key, value in direct_products.items():
        key_score = cosine_similarity(normalized_query, key)
        if key_score >= store.get("direct_product_min_score", 0.8):
            if isinstance(value, list):
                urls.extend(value)
            else:
                urls.append(value)

    for template in store.get("direct_url_templates", []):
        urls.append(template.format(slug=slugify_query(query), q=parse.quote_plus(query)))

    out = []
    seen = set()
    for url in urls:
        full_url = parse.urljoin(store["base_url"], url)
        if full_url not in seen:
            seen.add(full_url)
            out.append(full_url)
    return out


def infer_availability(page_text):
    text = page_text.lower()
    if "out of stock" in text or "sold out" in text:
        return "OutOfStock"
    if "in stock" in text or "add to cart" in text:
        return "InStock"
    return ""


def scrape_live_store(store, config, query):
    search_url_template = store.get("search_url")
    if search_url_template:
        search_url = format_search_url(search_url_template, query)
        try:
            search_html = read_cached_url(search_url, config, offline=False)
            candidates = find_product_links(
                store,
                query,
                search_html,
                search_url,
                store.get("max_product_pages", config.get("max_product_pages_per_store", 3)),
            )
        except (error.URLError, TimeoutError, OSError) as e:
            print(f"warning: search page failed for {store['name']}: {e}", file=sys.stderr)
            candidates = []
    else:
        candidates = []

    seen_urls = {candidate.url for candidate in candidates}
    for url in direct_product_urls(store, query):
        if url not in seen_urls:
            candidates.append(LinkCandidate(store["name"], url, url, cosine_similarity(query, url)))
            seen_urls.add(url)

    offers = []
    delay = config.get("request_delay_seconds", 0.5)
    for candidate in candidates:
        try:
            if delay:
                time.sleep(delay)
            product_html = read_cached_url(candidate.url, config, offline=False)
            offer = scrape_product_page(store, query, candidate.url, product_html)
            if offer:
                offers.append(offer)
        except (error.URLError, TimeoutError, OSError) as e:
            print(f"warning: failed to scrape {candidate.url}: {e}", file=sys.stderr)

    return offers


def scrape_fixture_store(store, query):
    offers = []
    for fixture in store.get("fixtures", []):
        product_url = parse.urljoin(store["base_url"], fixture)
        product_html = read_fixture(fixture)
        offer = scrape_product_page(store, query, product_url, product_html)
        if offer:
            offers.append(offer)
    return offers


def dedupe_offers(offers):
    best_by_key = {}
    for offer in offers:
        key = (offer.store, normalize_title(offer.title), round(offer.price, 2))
        if key not in best_by_key or offer.score > best_by_key[key].score:
            best_by_key[key] = offer
    return list(best_by_key.values())


def normalize_title(title):
    return " ".join(tokenize(title))


def rank_offers(offers, query, config):
    min_score = config.get("min_result_score", 0.25)
    ranked = [offer for offer in dedupe_offers(offers) if offer.score >= min_score]
    if ranked:
        best_score = max(offer.score for offer in ranked)
        score_window = config.get("result_score_window", 0.8)
        ranked = [offer for offer in ranked if offer.score >= best_score * score_window]
    ranked.sort(key=lambda item: (item.price, -item.score, item.store, item.title))
    return ranked


def metasearch(config_path, query, offline=False, ignore_robots=False):
    config = load_config(config_path)
    if ignore_robots:
        config["respect_robots_txt"] = False
    all_offers = []

    for store in config["stores"]:
        try:
            if offline:
                all_offers.extend(scrape_fixture_store(store, query))
            else:
                all_offers.extend(scrape_live_store(store, config, query))
        except Exception as e:
            print(f"warning: failed to search {store['name']}: {e}", file=sys.stderr)

    return rank_offers(all_offers, query, config)


def print_results(offers, limit=None):
    print("rank", "store", "price", "score", "availability", "title", "source", "link", sep="\t")
    for rank, offer in enumerate(offers[:limit], start=1):
        print(
            rank,
            offer.store,
            format_price(offer.price),
            f"{offer.score:.4f}",
            offer.availability,
            offer.title,
            offer.source,
            offer.link,
            sep="\t",
        )


def read_tsv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def evaluate(config_path, eval_path, offline=True, ignore_robots=False):
    rows = read_tsv(eval_path)
    total = 0
    top_store_correct = 0
    price_errors = []

    print("query", "expected_store", "actual_store", "expected_price", "actual_price", "correct", sep="\t")
    for row in rows:
        offers = metasearch(config_path, row["query"], offline=offline, ignore_robots=ignore_robots)
        if not offers:
            print(row["query"], row["best_store"], "NONE", row["best_price"], "NONE", "False", sep="\t")
            total += 1
            continue

        best = offers[0]
        expected_price = float(row["best_price"])
        correct = best.store == row["best_store"] and abs(best.price - expected_price) < 0.01
        top_store_correct += int(correct)
        price_errors.append(abs(best.price - expected_price))
        total += 1
        print(row["query"], row["best_store"], best.store, row["best_price"], f"{best.price:.2f}", correct, sep="\t")

    accuracy = top_store_correct / total if total else 0.0
    mean_price_error = sum(price_errors) / len(price_errors) if price_errors else 0.0
    print()
    print(f"Top-result accuracy: {accuracy:.2%}")
    print(f"Mean absolute price error: ${mean_price_error:.2f}")


def main():
    parser = argparse.ArgumentParser(description="MetaShopper: compare board-game prices across storefronts.")
    parser.add_argument("query", nargs="*", help="board game query, e.g. Azul or Wingspan")
    parser.add_argument("--config", default="stores.json", help="storefront configuration JSON")
    parser.add_argument("--limit", type=int, default=10, help="maximum results to print")
    parser.add_argument("--offline", action="store_true", help="use local product-page fixtures")
    parser.add_argument("--ignore-robots", action="store_true", help="override robots.txt checks in live mode")
    parser.add_argument("--eval", help="TSV file with query, best_store, best_price columns")
    args = parser.parse_args()

    if args.eval:
        evaluate(args.config, args.eval, offline=args.offline, ignore_robots=args.ignore_robots)
        return

    query = " ".join(args.query).strip()
    if not query:
        parser.error("provide a board game query, or use --eval")

    offers = metasearch(args.config, query, offline=args.offline, ignore_robots=args.ignore_robots)
    print_results(offers, args.limit)


if __name__ == "__main__":
    main()
