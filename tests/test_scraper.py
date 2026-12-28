#!/usr/bin/env python3
"""Offline unit tests for the B2B config-driven extraction engine."""
import json
import tempfile
import unittest
from pathlib import Path

from scraper import FieldSpec, compute_metrics, export_data, parse_items

SAMPLE_HTML = """
<div class="catalog">
  <article class="card">
    <h3><a href="/p/1" title="Industrial Sensor A">Sensor A</a></h3>
    <p class="price">£124.50</p>
    <p class="star-rating Four"></p>
    <ul class="tags"><li>IP67</li><li>4-20mA</li></ul>
  </article>
  <article class="card">
    <h3><a href="/p/2" title="Thermal Camera B">Camera B</a></h3>
    <p class="price">$899.00</p>
    <p class="star-rating Five"></p>
    <ul class="tags"><li>LWIR</li></ul>
  </article>
</div>
"""


class TestScraperEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.fields = [
            FieldSpec("title", "h3 a", "attr:title", required=True),
            FieldSpec("price", "p.price", "price", required=True),
            FieldSpec("rating", "p.star-rating", "rating"),
            FieldSpec("tags", "ul.tags li", "multi"),
            FieldSpec("sku", "span.sku", "text"),  # missing on purpose
        ]

    def test_parse_and_normalize(self) -> None:
        rows = parse_items(SAMPLE_HTML, self.fields, "article.card")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "Industrial Sensor A")
        self.assertEqual(rows[0]["price"], "124.50")
        self.assertEqual(rows[0]["rating"], "4")
        self.assertEqual(rows[0]["tags"], "IP67 | 4-20mA")
        self.assertEqual(rows[0]["sku"], "")

    def test_metrics_and_multiformat_export(self) -> None:
        rows = parse_items(SAMPLE_HTML, self.fields, "article.card")
        m = compute_metrics(rows, self.fields, elapsed_s=0.5, pages=1)
        self.assertEqual(m["rows_extracted"], 2)
        self.assertEqual(m["required_field_failures"], 0)
        self.assertEqual(m["field_completeness_pct"]["title"], 100.0)
        self.assertEqual(m["field_completeness_pct"]["sku"], 0.0)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "catalog"
            written = export_data(rows, base, [f.name for f in self.fields], "all")
            self.assertEqual(len(written), 3)
            parsed_json = json.loads((Path(td) / "catalog.json").read_text(encoding="utf-8"))
            self.assertEqual(len(parsed_json), 2)
            lines = (Path(td) / "catalog.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
