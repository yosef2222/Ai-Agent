"""Read public Schema.org Product/Offer data; never infer prices from snippets."""
import datetime as dt
import html
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser


def public_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password or p.port not in {None, 443}:
        raise ValueError('Карточки товаров требуют публичный HTTPS URL')
    addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('Локальные и служебные адреса не разрешены для карточек товаров')
    return url


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_page(url):
    public_url(url)
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; PersonalAgentLab/1.0)',
                                                 'Accept': 'text/html,application/xhtml+xml'})
    with urllib.request.build_opener(PublicRedirect()).open(request, timeout=12) as response:
        body = response.read(2_000_001)
        if len(body) > 2_000_000:
            raise ValueError('Карточка превышает 2 MB')
        return body.decode(response.headers.get_content_charset() or 'utf-8', errors='replace'), response.url


class StructuredHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.documents, self.meta = [], {}
        self.script = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'script' and attrs.get('type', '').lower().split(';')[0] == 'application/ld+json':
            self.script = []
        if tag in {'meta', 'link'}:
            key = attrs.get('property') or attrs.get('itemprop') or attrs.get('name')
            if key:
                self.meta[key] = attrs.get('content') or attrs.get('href', '')

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.script is not None:
            try:
                self.documents.append(json.loads(''.join(self.script)))
            except (ValueError, RecursionError):
                pass
            self.script = None


def kind(value, name):
    types = value.get('@type', [])
    return any(str(t).rsplit('/', 1)[-1] == name for t in (types if isinstance(types, list) else [types]))


def walk(value, depth=0):
    if depth > 30:
        return
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child, depth + 1)


def price_number(value):
    # Schema.org price uses a decimal point; ambiguous thousands separators are rejected.
    try:
        text = str(value).strip()
        if not re.fullmatch(r'\d+(?:\.\d{1,4})?', text):
            return None
        number = Decimal(text)
        return float(number) if number.is_finite() and number >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def parse_offers(text, url):
    parser = StructuredHTML()
    parser.feed(text)
    nodes = [node for doc in parser.documents for node in walk(doc)]
    refs = {n['@id']: n for n in nodes if isinstance(n.get('@id'), str) and len(n) > 1}
    products = [n for n in nodes if kind(n, 'Product')]
    offers = []
    for product in products:
        entries = product.get('offers', [])
        if not isinstance(entries, list):
            entries = [entries]
        expanded = []
        for entry in entries:
            if isinstance(entry, dict):
                entry = refs.get(entry.get('@id'), entry)
                if kind(entry, 'AggregateOffer'):
                    # A price range is not a purchasable single offer.
                    nested = entry.get('offers', [])
                    expanded.extend(nested if isinstance(nested, list) else [nested])
                else:
                    expanded.append(entry)
        for offer in expanded:
            if not isinstance(offer, dict):
                continue
            valid_until = str(offer.get('priceValidUntil', ''))
            if re.fullmatch(r'\d{4}-\d{2}-\d{2}', valid_until) and valid_until < dt.datetime.now(dt.timezone.utc).date().isoformat():
                continue
            amount = price_number(offer.get('price'))
            currency = str(offer.get('priceCurrency', '')).upper()
            if amount is None or not re.fullmatch('[A-Z]{3}', currency):
                continue
            availability = str(offer.get('availability', '')).rsplit('/', 1)[-1] or 'Unknown'
            seller = offer.get('seller', {})
            gtin = next((str(product[k]) for k in ('gtin', 'gtin13', 'gtin12', 'gtin14', 'gtin8') if product.get(k)), None)
            offers.append({'title': html.unescape(str(product.get('name', 'Товар')))[:300],
                'price': amount, 'currency': currency, 'availability': availability,
                'in_stock': True if availability in {'InStock', 'LimitedAvailability', 'OnlineOnly'} else
                    False if availability in {'OutOfStock', 'SoldOut', 'Discontinued'} else None,
                'seller': str(seller.get('name', ''))[:200] if isinstance(seller, dict) else str(seller)[:200],
                'condition': str(offer.get('itemCondition', 'Unknown')).rsplit('/', 1)[-1],
                'gtin': gtin, 'model': str(product.get('mpn') or product.get('model') or '')[:200],
                'url': urllib.parse.urljoin(url, str(offer.get('url') or url)) if
                    urllib.parse.urlsplit(urllib.parse.urljoin(url, str(offer.get('url') or url))).hostname == urllib.parse.urlsplit(url).hostname else url,
                'source_url': url, 'source': 'Schema.org Product/Offer'})
    if not offers and parser.meta.get('product:price:amount') and parser.meta.get('og:title'):
        # OpenGraph product price is also structured; absence of stock metadata stays unknown.
        m = parser.meta
        synthetic = {'@type': 'Product', 'name': m['og:title'], 'offers': {'@type': 'Offer',
            'price': m['product:price:amount'], 'priceCurrency': m.get('product:price:currency', ''),
            'availability': m.get('product:availability', '')}}
        offers = parse_offers('<script type="application/ld+json">'+json.dumps(synthetic)+'</script>', url)
        for offer in offers:
            offer['source'] = 'OpenGraph product metadata'
    return offers


def search_products(query, max_price=None, currency=None, in_stock_only=False, urls=None):
    from .integrations import search_web
    import os
    if not query.strip() or len(query) > 500:
        raise ValueError('Укажите товар: 1–500 символов')
    if max_price is not None and (not isinstance(max_price, (int, float)) or max_price < 0):
        raise ValueError('Бюджет должен быть неотрицательным числом')
    currency = currency.upper() if currency else None
    if currency and not re.fullmatch('[A-Z]{3}', currency):
        raise ValueError('Валюта: ISO 4217, например RUB')
    if max_price is not None and not currency:
        raise ValueError('Для бюджета укажите валюту')
    checked_at = dt.datetime.now(dt.timezone.utc).isoformat()
    errors, candidates = [], []
    if urls:
        candidates = list(dict.fromkeys(urls))[:12]
    else:
        markets = [m.strip().lower() for m in os.getenv('MARKETPLACES', 'ozon.ru,wildberries.ru,market.yandex.ru').split(',') if m.strip()][:5]
        if any(not re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', m) for m in markets):
            raise ValueError('MARKETPLACES должен содержать доменные имена')
        def find(market):
            try:
                isbn = re.search(r'(?<!\d)(97[89]\d{10})(?!\d)', query)
                if isbn and market == 'booklooker.de':
                    return market, ['https://www.booklooker.de/B%C3%BCcher/Angebote/isbn=' + isbn[1]], None
                rows = search_web(query + ' site:' + market, 10)
                matches = [r['url'] for r in rows if (urllib.parse.urlsplit(r['url']).hostname or '').lower().removeprefix('www.') == market
                           or (urllib.parse.urlsplit(r['url']).hostname or '').lower().endswith('.' + market)]
                if isbn:
                    matches = [u for u in matches if isbn[1] in u]
                return market, matches[:3], None if matches else 'Нет карточек этого маркетплейса в выдаче'
            except Exception as exc:
                return market, [], type(exc).__name__
        with ThreadPoolExecutor(max_workers=5) as pool:
            for market, matches, error in pool.map(find, markets):
                candidates.extend(matches)
                if error:
                    errors.append({'source': market, 'reason': error})
    def inspect(url):
        try:
            text, final_url = read_page(url)
            offers = parse_offers(text, final_url)
            if not offers and urllib.parse.urlsplit(final_url).hostname in {'www.abebooks.com', 'www.abebooks.de'}:
                # Catalogue lowPrice is only a range; follow concrete seller cards for exact offers.
                links = re.findall(r'href="([^"<>]*BookDetailsPL\?[^"<>]*)"', text)
                for link in list(dict.fromkeys(links))[:2]:
                    detail = urllib.parse.urljoin(final_url, html.unescape(link))
                    if urllib.parse.urlsplit(detail).hostname == urllib.parse.urlsplit(final_url).hostname:
                        try:
                            body, actual = read_page(detail)
                            offers.extend(parse_offers(body, actual))
                        except Exception:
                            pass
            isbn = re.search(r'(?<!\d)(97[89]\d{10})(?!\d)', query)
            if isbn:
                offers = [o for o in offers if o['gtin'] == isbn[1]]
            return offers, None if offers else {'source': url, 'reason': 'Нет доступной структурированной цены; возможно JS, CAPTCHA или страница категории'}
        except urllib.error.HTTPError as exc:
            return [], {'source': url, 'reason': 'HTTP ' + str(exc.code)}
        except Exception as exc:
            return [], {'source': url, 'reason': type(exc).__name__}
    found = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for rows, error in pool.map(inspect, list(dict.fromkeys(candidates))[:15]):
            found.extend(rows)
            if error:
                errors.append(error)
    unique = {}
    for offer in found:
        offer['marketplace'] = urllib.parse.urlsplit(offer['url']).hostname
        offer['checked_at'] = checked_at
        key = (offer['url'], offer['title'], offer['price'], offer['currency'], offer['seller'], offer['condition'])
        unique[key] = offer
    all_offers = list(unique.values())
    offers = [o for o in all_offers if (not currency or o['currency'] == currency)
              and (max_price is None or o['price'] <= max_price) and (not in_stock_only or o['in_stock'] is True)]
    offers.sort(key=lambda o: (o['currency'], o['price'], o['title']))
    groups = {}
    for offer in offers:
        if offer['gtin'] and offer['in_stock'] is True:
            groups.setdefault((offer['gtin'], offer['currency'], offer['condition']), []).append(offer)
    comparisons = [{'gtin': gtin, 'currency': cur, 'condition': condition, 'lowest_price': min(o['price'] for o in rows),
                    'sources': sorted({o['marketplace'] for o in rows})}
                   for (gtin, cur, condition), rows in groups.items() if len({o['marketplace'] for o in rows}) > 1]
    # Keep tool results small enough for the native agent context; show every source before extras.
    first, rest, seen = [], [], set()
    for offer in offers:
        representative = (offer['marketplace'], offer['condition'], offer['currency'])
        if representative not in seen:
            first.append(offer)
            seen.add(representative)
        else:
            rest.append(offer)
    displayed = sorted((first + rest)[:10], key=lambda o: (o['currency'], o['price']))
    return {'query': query, 'checked_at': checked_at, 'offers': displayed, 'matching_offers': len(offers), 'offers_before_filters': len(all_offers),
        'comparable_products': comparisons, 'sources_checked': len(set(candidates)), 'errors': errors,
        'status': 'offers_found' if offers else 'filtered_out' if all_offers else 'no_verified_prices',
        'note': 'Цена и наличие взяты из карточки на момент проверки. Доставка, регион и скидки аккаунта не учтены. '
                'Сортировка внутри валюты; одинаковость товара подтверждается только общим GTIN. Не смешивай разные модели и комплектации. '
                'Unknown — наличие не подтверждено. Показаны до 10 предложений, matching_offers — полное число; '
                'не называй видимое предложение единственным, если выдача сокращена. Пустая выдача и ошибки не означают, что товара нет в продаже.'}
