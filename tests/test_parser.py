#!/usr/bin/env python3
"""Parser tests for Vocab Shorts Studio.

The bundled files in samples/ are the fixtures, so the expected counts
come from real documents instead of hand-made strings.

Run:  python -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import parser as doc_parser  # noqa: E402

try:
    import pymupdf  # noqa: F401
    _PDF_AVAILABLE = True
except ImportError:
    _PDF_AVAILABLE = False

SAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples")


def _load(name):
    with open(os.path.join(SAMPLES, name), "rb") as f:
        return f.read()


class TestSampleDocuments(unittest.TestCase):
    def test_csv_sample(self):
        result = doc_parser.parse_document(_load("sample_vocab.csv"), "sample_vocab.csv")
        self.assertEqual(len(result["words"]), 12)
        self.assertEqual(len(result["idioms"]), 2)
        first = result["words"][0]
        self.assertEqual(first["word"], "ubiquitous")
        self.assertEqual(first["pos"], "형")
        self.assertIn("어디에나 있는", first["meaning"])
        self.assertTrue(first["example"].startswith("Smartphones"))
        self.assertEqual(result["meta"]["engine"], "table")

    def test_markdown_sample(self):
        result = doc_parser.parse_document(_load("sample_vocab.md"), "sample_vocab.md")
        self.assertEqual(len(result["words"]), 6)
        self.assertEqual(len(result["idioms"]), 1)
        self.assertEqual(result["words"][0]["word"], "resilient")
        self.assertEqual(result["meta"]["title"], "오늘의 영단어 (마크다운 표 예시)")

    def test_reading_sample(self):
        result = doc_parser.parse_document(_load("sample_reading.txt"), "sample_reading.txt")
        self.assertEqual(len(result["words"]), 5)
        self.assertEqual(result["idioms"], [])
        self.assertEqual(result["words"][0]["word"], "resilience")

    @unittest.skipUnless(_PDF_AVAILABLE, "pymupdf not installed")
    def test_pdf_sample(self):
        result = doc_parser.parse_document(_load("sample_words.pdf"), "sample_words.pdf")
        self.assertEqual(len(result["words"]), 10)
        self.assertEqual(len(result["idioms"]), 3)
        self.assertEqual(result["words"][0]["word"], "negotiate")


class TestEdgeCases(unittest.TestCase):
    def test_empty_document(self):
        result = doc_parser.parse_document(b"", "empty.txt")
        self.assertEqual(result["words"], [])
        self.assertEqual(result["idioms"], [])
        self.assertTrue(result["notes"])

    def test_plain_line_with_english_pos(self):
        text = "ubiquitous (adj) present everywhere\n".encode("utf-8")
        result = doc_parser.parse_document(text, "words.txt")
        self.assertEqual(len(result["words"]), 1)
        self.assertEqual(result["words"][0]["word"], "ubiquitous")
        self.assertIn("present everywhere", result["words"][0]["meaning"])

    def test_unknown_extension_falls_back_to_text(self):
        text = "ubiquitous (adj) present everywhere\n".encode("utf-8")
        result = doc_parser.parse_document(text, "words.xyz")
        self.assertEqual(len(result["words"]), 1)
        self.assertEqual(result["words"][0]["word"], "ubiquitous")


if __name__ == "__main__":
    unittest.main()
