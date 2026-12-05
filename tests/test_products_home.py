import json
import os
import unittest
from unittest.mock import patch
from assistant import integrations
from assistant.products import parse_offers, search_products, public_url


def page(price='12.50', currency='EUR', stock='InStock', condition='NewCondition'):
    value = {'@type': 'Product', 'name': 'Модель A', 'gtin13': '9780135957059',
             'offers': {'@type': 'Offer', 'price': price, 'priceCurrency': currency,
                        'availability': 'https://schema.org/'+stock, 'itemCondition': 'https://schema.org/'+condition}}
    return '<script type="application/ld+json">'+json.dumps(value)+'</script>'


class ProductsTests(unittest.TestCase):
    def test_extract_prices_stock_and_unknown(self):
        row = parse_offers(page(), 'https://market.example/item')[0]
        self.assertEqual((row['price'], row['currency'], row['in_stock']), (12.5, 'EUR', True))
        self.assertIsNone(parse_offers(page(stock=''), 'https://market.example/item')[0]['in_stock'])
        self.assertEqual(parse_offers(page(price='1,200'), 'https://market.example/item'), [])
        self.assertEqual(parse_offers('<p>Only €99! In stock!</p>', 'https://market.example/item'), [])

    def test_aggregate_low_price_is_not_an_offer(self):
        text = '<script type="application/ld+json">'+json.dumps({'@type':'Product', 'name':'A',
            'offers': {'@type':'AggregateOffer','lowPrice':10,'priceCurrency':'EUR'}})+'</script>'
        self.assertEqual(parse_offers(text, 'https://market.example'), [])

    def test_filter_sort_currency_stock_condition_and_partial_failure(self):
        urls = ['https://a.example/one', 'https://b.example/two', 'https://c.example/bad', 'https://d.example/usd', 'https://e.example/used']
        def read(url):
            if 'c.example' in url:
                raise TimeoutError()
            return (page('25') if 'a.example' in url else page('15', stock='OutOfStock') if 'b.example' in url
                    else page('10', 'USD') if 'd.example' in url else page('5', condition='UsedCondition')), url
        with patch('assistant.products.read_page', side_effect=read):
            r = search_products('Модель A', max_price=30, currency='EUR', in_stock_only=True, urls=urls)
        self.assertEqual([o['price'] for o in r['offers']], [5,25])
        self.assertEqual(r['comparable_products'], [])  # Used and new are different groups.
        self.assertEqual(len(r['errors']), 1)

    def test_comparison_same_gtin_condition_currency_only(self):
        with patch('assistant.products.read_page', side_effect=lambda u: (page(),u)):
            r = search_products('A', urls=['https://a.example/a','https://b.example/a'])
        self.assertEqual(len(r['comparable_products']), 1)
        self.assertEqual(r['comparable_products'][0]['lowest_price'],12.5)

    def test_search_filters_wrong_domains_and_no_prices_status(self):
        with patch.dict(os.environ, {'MARKETPLACES':'market.example'}), \
             patch('assistant.integrations.search_web',return_value=[{'url':'https://other.example/a'},{'url':'https://market.example/a'}]), \
             patch('assistant.products.read_page',return_value=('<p>captcha</p>','https://market.example/a')) as read:
            r=search_products('A')
        self.assertEqual(r['status'],'no_verified_prices')
        read.assert_called_once_with('https://market.example/a')

    def test_local_and_secret_urls_rejected(self):
        for u in ['http://example.org','https://user:pass@example.org','https://127.0.0.1/x','https://169.254.169.254/x','https://[::1]/']:
            with self.assertRaises(ValueError):
                public_url(u)


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'HOME_ASSISTANT_URL':'http://127.0.0.1:8123', 'HOME_ASSISTANT_TOKEN':'test', 'HOME_ASSISTANT_DEMO':'1'})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_control_reads_before_and_after_and_reports_demo(self):
        with patch('assistant.integrations.fetch', side_effect=['{"state":"off"}','[]','{"state":"on"}']) as fetch:
            r=integrations.home_assistant('light','turn_on','light.demo')
        self.assertTrue(r['confirmed'])
        self.assertTrue(r['demo'])
        self.assertEqual(fetch.call_args_list[1].args[2],b'{"entity_id": "light.demo"}')

    def test_wrong_domain_unavailable_and_not_confirmed(self):
        with patch('assistant.integrations.fetch') as fetch:
            with self.assertRaises(ValueError):
                integrations.home_assistant('light','turn_on','switch.demo')
            fetch.assert_not_called()
        with patch('assistant.integrations.fetch',return_value='{"state":"unavailable"}') as fetch:
            with self.assertRaises(RuntimeError):
                integrations.home_assistant('light','turn_on','light.demo')
            self.assertEqual(fetch.call_count,1)
        with patch('assistant.integrations.fetch',side_effect=['{"state":"off"}','[]','{"state":"off"}']):
            self.assertFalse(integrations.home_assistant('light','turn_on','light.demo')['confirmed'])
