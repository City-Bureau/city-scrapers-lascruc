import re
from datetime import datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import scrapy
from city_scrapers_core.items import Meeting
from city_scrapers_core.spiders import CityScrapersSpider
from dateutil.relativedelta import relativedelta
from scrapy import signals
from twisted.python.failure import Failure
from w3lib.url import add_or_replace_parameter

# "November 19, 2026 9:00 am - 10:00 am" or "July 7, 2026 5:30 pm"
DATE_RE = re.compile(
    r"^(?P<date>\w+ \d{1,2}, \d{4})\s+(?P<start>\d{1,2}:\d{2} [ap]m)"
    r"(?:\s*-\s*(?P<end>\d{1,2}:\d{2} [ap]m))?$",
    flags=re.IGNORECASE,
)
CANCELLED_RE = re.compile(r"^\s*CANCELL?ED\b[\s:\-–]*", flags=re.IGNORECASE)


class SunlandParkSourceError(Exception):
    """The Sunland Park meetings calendar could not be read, so meetings
    would be missed."""


class LasCrucesSunlandParkCityMixin(CityScrapersSpider):
    """
    Meetings come from the City of Sunland Park's public meetings calendar, a
    GovStack events module (the same platform as
    city-scrapers-grand-rapids' gra_city mixin). Each spider searches the
    calendar once per category in `categories` over a date range. The results
    table has the date, title, detail page and document links (agenda, agenda
    packet, minutes, livestream/recording) for every meeting, so meeting detail
    pages are not requested.

    The site answers 403 to the project's user agent and redirects to a
    reCAPTCHA page when requests come too fast, so requests send a browser
    user agent and are made one at a time with a delay. When a run looks
    broken (a request failed, the reCAPTCHA page was served, the page layout
    changed or no meetings were found) one SunlandParkSourceError listing
    every problem is sent to Sentry.

    Meetings are held until every search page is in, and yielded only if the
    run is complete. If any search request failed, got the reCAPTCHA page, or
    the page layout changed (a page without the search form or a row that
    could not be parsed), the run yields no meetings. A partial run would
    otherwise make core's DiffPipeline publish each missing upcoming meeting
    as cancelled; with zero meetings its diff guard keeps the previous feed.
    """

    name = None
    agency = None
    categories = None
    classification = None

    _required_vars = ["name", "agency", "categories", "classification"]

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        missing_vars = [var for var in cls._required_vars if not getattr(cls, var)]
        if missing_vars:
            raise NotImplementedError(
                f"{cls.__name__} must define the following static variable(s): "
                f"{', '.join(missing_vars)}."
            )

    timezone = "America/Denver"
    base_url = "https://events.sunlandpark-nm.gov"
    source_url = "https://events.sunlandpark-nm.gov/publicmeetings"
    search_url = "https://events.sunlandpark-nm.gov/publicmeetings/Index"
    location = {
        "name": "City Council Chambers",
        "address": "1000 McNutt Rd. Suite A, Sunland Park, NM 88063",
    }

    UA_HEADER = "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Mobile Safari/537.36"  # noqa

    custom_settings = {
        "ROBOTSTXT_OBEY": False,
        "DOWNLOAD_DELAY": 5,
        "RANDOMIZE_DOWNLOAD_DELAY": True,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
    }

    years_back = 2
    months_ahead = 6

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages_requested = 0
        self._pages_ok = 0
        self._failed_requests = 0
        self._captcha_pages = 0
        self._layout_errors = 0
        self._rows_seen = 0
        self._rows_skipped = 0
        self._meetings_parsed = 0
        self._pending_pages = 0
        self._meetings = []
        self._seen_meetings = set()

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider._on_spider_closed, signal=signals.spider_closed)
        return spider

    def start_requests(self):
        now = datetime.now(tz=ZoneInfo(self.timezone))
        start_date = now - relativedelta(years=self.years_back)
        end_date = now + relativedelta(months=self.months_ahead)
        for category in self.categories:
            params = {
                "action": "search",
                "StartDate": start_date.strftime("%m/%d/%y"),
                "EndDate": end_date.strftime("%m/%d/%y"),
                "Category": category,
            }
            yield self._search_request(
                f"{self.search_url}?{urlencode(params)}", category=category, page=0
            )

    def _search_request(self, url, category, page):
        self._pages_requested += 1
        self._pending_pages += 1
        return scrapy.Request(
            url=url,
            headers={"User-Agent": self.UA_HEADER},
            callback=self.parse,
            errback=self._request_failed,
            cb_kwargs={"category": category, "page": page},
            dont_filter=True,
        )

    def parse(self, response, category=None, page=0):
        yield from self._parse_page(response, category, page)
        yield from self._page_done()

    def _parse_page(self, response, category, page):
        """Hold this page's meetings and request the category's next page"""
        if "/recaptcha" in response.url.lower():
            self._captcha_pages += 1
            self.logger.warning(
                "Sunland Park calendar served its reCAPTCHA page for %s (page %s)",
                category,
                page,
            )
            return

        if not response.css("#CalendarSearchForm"):
            self._layout_errors += 1
            self.logger.warning(
                "Sunland Park calendar page has no search form: %s", response.url
            )
            return

        self._pages_ok += 1
        column_titles = self._parse_column_titles(response)
        for row in response.css(".EVN_table tbody tr"):
            self._rows_seen += 1
            meeting = self._parse_meeting(row, response, column_titles)
            if meeting:
                self._meetings.append(meeting)

        next_page = page + 1
        if next_page < self._total_pages(response):
            yield self._search_request(
                add_or_replace_parameter(response.url, "Page", str(next_page)),
                category=category,
                page=next_page,
            )

    def _page_done(self):
        """Once the last search page is in, yield the held meetings if the run is
        complete, otherwise none of them"""
        self._pending_pages -= 1
        if self._pending_pages > 0:
            return
        if self._run_complete():
            yield from self._meetings
        elif self._meetings:
            self.logger.warning(
                "Withholding %s meeting(s): the run is incomplete",
                len(self._meetings),
            )

    def _run_complete(self):
        return not (
            self._failed_requests
            or self._captcha_pages
            or self._layout_errors
            or self._rows_skipped
        )

    def _parse_meeting(self, row, response, column_titles):
        title_link = row.css('td[headers="c2"] a')
        raw_title = " ".join(" ".join(title_link.css("::text").getall()).split())
        start, end = self._parse_start_end(row)
        if not raw_title or start is None:
            self._rows_skipped += 1
            self.logger.warning(
                "Skipping row without a title or start time: %r",
                " ".join(" ".join(row.css("::text").getall()).split()),
            )
            return None

        # Each meeting has its own detail page, so two meetings at the same time
        # (a cancelled meeting and its replacement, say) are both kept
        href = title_link.attrib.get("href")
        source = response.urljoin(href) if href else self.source_url
        key = source if href else (start, raw_title)
        if key in self._seen_meetings:
            self.logger.info("Skipping duplicate meeting: %s", key)
            return None
        self._seen_meetings.add(key)

        meeting = Meeting(
            title=self._parse_title(raw_title),
            description="",
            classification=self.classification,
            start=start,
            end=end,
            all_day=False,
            time_notes="",
            location=dict(self.location),
            links=self._parse_links(row, response, column_titles),
            source=source,
        )
        meeting["status"] = self._get_status(meeting, text=raw_title)
        meeting["id"] = self._get_id(meeting)
        self._meetings_parsed += 1
        return meeting

    def _parse_start_end(self, row):
        """Start and end, or (None, None) when the date can't be read, so the row
        is counted as skipped instead of stopping the rest of the page"""
        text = " ".join(" ".join(row.css('td[headers="c1"] ::text').getall()).split())
        match = DATE_RE.match(text)
        if not match:
            return None, None
        try:
            start = datetime.strptime(
                f"{match['date']} {match['start'].lower()}", "%B %d, %Y %I:%M %p"
            )
            end = None
            if match["end"]:
                end = datetime.strptime(
                    f"{match['date']} {match['end'].lower()}", "%B %d, %Y %I:%M %p"
                )
        except ValueError as exc:
            self.logger.warning("Could not parse meeting date %r: %s", text, exc)
            return None, None
        return start, end

    def _parse_title(self, raw_title):
        """Drop "CANCELLED:" style prefixes; the status keeps the cancellation."""
        title = CANCELLED_RE.sub("", raw_title).strip()
        return title or raw_title

    def _parse_column_titles(self, response):
        """Map each document column's header id to its label, e.g. "Minutes"."""
        titles = {}
        for th in response.css(".EVN_table thead th"):
            th_id = th.attrib.get("id")
            label = " ".join(" ".join(th.css("::text").getall()).split())
            if th_id and th_id not in ("c1", "c2") and label:
                titles[th_id] = label.replace(" \\ ", " / ")
        return titles

    def _parse_links(self, row, response, column_titles):
        links = []
        for cell in row.css("td"):
            column_title = column_titles.get(cell.attrib.get("headers"))
            if not column_title:
                continue
            for link in cell.css("a"):
                href = link.attrib.get("href")
                if not href:
                    continue
                link_text = " ".join(" ".join(link.css("::text").getall()).split())
                title = (
                    link_text
                    if column_title.lower() == "other" and link_text
                    else column_title
                )
                links.append({"title": title, "href": response.urljoin(href)})
        return links

    def _total_pages(self, response):
        script = " ".join(response.css("script::text").getall())
        match = re.search(r"bootpag\(\s*\{[^}]*total\s*:\s*(\d+)", script)
        return int(match.group(1)) if match else 1

    def _request_failed(self, failure):
        self._failed_requests += 1
        request = getattr(failure, "request", None)
        self.logger.warning(
            "Request failed: %s %r", getattr(request, "url", ""), failure.value
        )
        return list(self._page_done())

    def _on_spider_closed(self, spider, reason):
        """
        Send one SunlandParkSourceError to Sentry when the run looks broken:
        a request failed, the reCAPTCHA page was served, the page layout
        changed (a page without the search form or a row that could not be
        parsed), or no meetings were found at all.
        """
        problems = []
        if self._failed_requests:
            problems.append(f"{self._failed_requests} failed request(s)")
        if self._captcha_pages:
            problems.append(f"{self._captcha_pages} reCAPTCHA page(s)")
        if self._layout_errors or self._rows_skipped:
            problems.append(
                f"page layout changed ({self._layout_errors} page(s) without the "
                f"search form, {self._rows_skipped} row(s) could not be parsed)"
            )
        if reason == "finished" and self._meetings_parsed == 0:
            problems.append("0 meetings parsed")

        if problems:
            withheld = "" if self._run_complete() else ", all withheld"
            summary = (
                f"(finish_reason={reason}, "
                f"pages ok={self._pages_ok}/{self._pages_requested}, "
                f"rows={self._rows_seen}, "
                f"meetings={self._meetings_parsed}{withheld})"
            )
            self._report_error(
                SunlandParkSourceError(f"{self.name}: {'; '.join(problems)} {summary}")
            )

    def _report_error(self, exc):
        """
        Send exc to Sentry through the spider_error signal. It is logged as a
        warning: Sentry's logging integration turns ERROR records into events
        too, which would report it twice.
        """
        self.logger.warning(str(exc))
        self.crawler.stats.inc_value(
            f"spider_exceptions/{exc.__class__.__name__}", spider=self
        )
        self.crawler.signals.send_catch_log(
            signal=signals.spider_error,
            failure=Failure(exc),
            response=None,
            spider=self,
        )
