"""OpenStax scraper + page-data-collector.

Turns OpenStax math textbooks into AI-ready JSON. The single-page parser is the
smallest entry point:

    from openstax_scraper.adapters.openstax import OpenStaxAdapter

    adapter = OpenStaxAdapter()
    page = adapter.parse_page(url, html)
"""

__version__ = "0.1.3"
SCRAPER_VERSION = __version__
