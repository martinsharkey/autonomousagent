"""Fetch a web page and pull out its readable text."""

from html.parser import HTMLParser
from typing import Optional

import requests


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skipping += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data):
        if not self._skipping and data.strip():
            self.parts.append(data.strip())


class WebScraper:
    def __init__(self, url: Optional[str] = None, timeout: float = 10):
        self.url = url
        self.timeout = timeout

    def fetch(self, url: str) -> Optional[str]:
        """Return the page body, or None if it cannot be fetched."""
        try:
            response = requests.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException:
            return None
        return response.text

    def parse_text(self, html: str) -> str:
        parser = _TextExtractor()
        parser.feed(html)
        parser.close()
        return " ".join(parser.parts)

    def scrape(self) -> Optional[str]:
        return self.fetch(self.url)
