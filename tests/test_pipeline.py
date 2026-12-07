"""Offline regression checks for extraction and tenant boundaries."""

import json
import unittest
from unittest.mock import patch

from backend.main import Settings
from backend.network import checked_url
from backend.scraper import crawl, page_chunks


class ExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_shopify_variant_and_nested_sitemap(self):
        site = "https://store.example/"
        product = {
            "handle": "tea",
            "title": "Green tea",
            "body_html": "<p>Loose leaf.</p>",
            "variants": [
                {
                    "id": 123,
                    "title": "50g",
                    "price": "4.50",
                    "sku": "GT50",
                    "available": False,
                }
            ],
        }
        pages = {
            site + "products.json?limit=250&page=1": json.dumps(
                {"products": [product]}
            ),
            site + "cart.js": '{"currency":"GBP"}',
            site + "sitemap.xml": "<sitemapindex><sitemap><loc>"
            + site
            + "pages.xml</loc></sitemap></sitemapindex>",
            site + "pages.xml": "<urlset><url><loc>"
            + site
            + "policies</loc></url></urlset>",
            site: "<main><h1>Shop</h1></main>",
            site
            + "policies": "<nav>Menu</nav><main><h2>Delivery</h2><p>Five days.</p></main>",
        }

        async def fetch(_, url):
            return pages[url]

        with patch("backend.scraper.network.fetch", fetch):
            records = [r async for r in crawl(None, site, 3)]
        (product,) = [r for r in records if r[1] == "product"]
        self.assertEqual(product[3]["currency"], "GBP")
        self.assertEqual(product[3]["price"], "4.50")
        self.assertIs(product[3]["stock_status"], False)
        self.assertEqual(product[0], site + "products/tea?variant=123")
        (policy,) = [r for r in records if r[1] == "policy"]
        self.assertIn("Five days.", policy[2])
        self.assertNotIn("Menu", policy[2])

    def test_json_ld_and_heading_overlap(self):
        data = {
            "@graph": [
                {
                    "@type": "Product",
                    "name": "Lesson",
                    "offers": {"price": "20.00", "priceCurrency": "EUR"},
                }
            ]
        }
        html = (
            '<script type="application/ld+json">'
            + json.dumps(data)
            + "</script><main><h2>About</h2>"
            + "words " * 1000
            + "</main>"
        )
        product, *chunks = page_chunks(html, "https://site.example/services")
        self.assertEqual(product[3]["price"], "20.00")
        self.assertGreater(len(chunks), 1)
        self.assertEqual(chunks[0][2][-300:], chunks[1][2][:300])
        self.assertTrue(all(c[1] == "service" for c in chunks))


class DestinationTests(unittest.TestCase):
    def test_private_destinations(self):
        for url in [
            "http://127.0.0.1",
            "http://127.1",
            "http://2130706433",
            "https://[::1]",
            "file:///local",
            "https://name:pass@site.example",
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                checked_url(url)

    def test_bot_domains(self):
        data = {
            "name": "Studio",
            "business_type": "service",
            "website_url": "https://studio.example",
        }
        self.assertEqual(
            Settings(**data).columns()["allowed_domains"], ["studio.example"]
        )
        self.assertEqual(
            Settings(**data, allowed_domains=["Shop.Example"]).allowed_domains,
            ["shop.example"],
        )
        with self.assertRaises(ValueError):
            Settings(**data, allowed_domains=["*.example"])
