from datetime import datetime
from os.path import dirname, join
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from city_scrapers_core.constants import (
    CANCELLED,
    CITY_COUNCIL,
    COMMISSION,
    PASSED,
    TENTATIVE,
)
from city_scrapers_core.utils import file_response
from freezegun import freeze_time
from scrapy.http import HtmlResponse, Request

from city_scrapers.mixins.lascruc_sunland_park_city import (
    LasCrucesSunlandParkCityMixin,
    SunlandParkSourceError,
)
from city_scrapers.spiders.lascruc_sunland_park_city import (
    LascrucSunlandParkCityCouncilSpider,
    LascrucSunlandParkPlanningAndZoningSpider,
)

FILES = join(dirname(__file__), "files")
SEARCH_URL = (
    "https://events.sunlandpark-nm.gov/publicmeetings/Index?action=search"
    "&StartDate=12%2F08%2F24&EndDate=06%2F08%2F27&Category={}"
)
FROZEN_TIME = "2026-12-08"
CITY_COUNCIL_CHAMBERS = {
    "name": "City Council Chambers",
    "address": "1000 McNutt Rd. Suite A, Sunland Park, NM 88063",
}


def _response(filename, category):
    return file_response(
        join(FILES, filename), url=SEARCH_URL.format(category.replace(" ", "+"))
    )


def _parse(spider_class, filename, category):
    with freeze_time(FROZEN_TIME):
        spider = spider_class()
        return list(spider.parse(_response(filename, category), category=category))


@pytest.fixture
def council_items():
    return _parse(
        LascrucSunlandParkCityCouncilSpider,
        "lascruc_sunland_park_city_council.html",
        "Regular City Council Meeting",
    )


@pytest.fixture
def work_session_items():
    return _parse(
        LascrucSunlandParkCityCouncilSpider,
        "lascruc_sunland_park_city_work_session.html",
        "City Council Work Session",
    )


@pytest.fixture
def pz_items():
    return _parse(
        LascrucSunlandParkPlanningAndZoningSpider,
        "lascruc_sunland_park_city_planning_and_zoning.html",
        "Planning and Zoning",
    )


@pytest.fixture
def special_pz_items():
    return _parse(
        LascrucSunlandParkPlanningAndZoningSpider,
        "lascruc_sunland_park_city_special_planning_and_zoning.html",
        "Special planning and zoning",
    )


# Spider configuration


def test_spider_attributes():
    council = LascrucSunlandParkCityCouncilSpider()
    assert council.name == "lascruc_sunland_park_city_council"
    assert council.agency == "Sunland Park City Council"
    assert council.classification == CITY_COUNCIL
    assert council.categories == [
        "Regular City Council Meeting",
        "City Council Work Session",
    ]

    pz = LascrucSunlandParkPlanningAndZoningSpider()
    assert pz.name == "lascruc_sunland_park_planning_and_zoning"
    assert pz.agency == "Sunland Park Planning and Zoning Commission"
    assert pz.classification == COMMISSION
    assert pz.categories == ["Planning and Zoning", "Special planning and zoning"]
    assert council.location == pz.location == CITY_COUNCIL_CHAMBERS


def test_missing_required_vars():
    with pytest.raises(NotImplementedError, match="categories, classification"):
        type(
            "BadSpider",
            (LasCrucesSunlandParkCityMixin,),
            {"name": "bad", "agency": "Bad"},
        )


@freeze_time("2026-12-08 12:00:00")
def test_start_requests():
    spider = LascrucSunlandParkCityCouncilSpider()
    requests = list(spider.start_requests())
    assert len(requests) == 2
    categories = []
    for request in requests:
        url = urlparse(request.url)
        assert url.netloc == "events.sunlandpark-nm.gov"
        assert url.path == "/publicmeetings/Index"
        query = parse_qs(url.query)
        assert query["action"] == ["search"]
        assert query["StartDate"] == ["12/08/24"]
        assert query["EndDate"] == ["06/08/27"]
        categories.append(query["Category"][0])
        assert request.headers["User-Agent"] == spider.UA_HEADER.encode()
        assert request.cb_kwargs["page"] == 0
        assert request.errback is not None
    assert categories == spider.categories


@freeze_time("2026-12-08 03:00:00")
def test_start_requests_use_local_date():
    # 03:00 UTC on December 8 is still December 7 in Sunland Park
    spider = LascrucSunlandParkCityCouncilSpider()
    query = parse_qs(urlparse(next(spider.start_requests()).url).query)
    assert query["StartDate"] == ["12/07/24"]
    assert query["EndDate"] == ["06/07/27"]


def test_polite_settings():
    settings = LasCrucesSunlandParkCityMixin.custom_settings
    assert settings["DOWNLOAD_DELAY"] >= 5
    assert settings["CONCURRENT_REQUESTS_PER_DOMAIN"] == 1


# City Council: Regular City Council Meeting


def test_council_count(council_items):
    assert len(council_items) == 14


def test_council_title(council_items):
    assert council_items[0]["title"] == "City Council Meeting"
    assert council_items[7]["title"] == "Special City Council Meeting"
    assert council_items[9]["title"] == "City Council Special Meeting"


def test_council_cancelled_titles_and_status(council_items):
    cancelled = [item for item in council_items if item["status"] == CANCELLED]
    assert [item["start"] for item in cancelled] == [
        datetime(2026, 11, 3, 17, 30),
        datetime(2026, 12, 1, 17, 30),
        datetime(2026, 12, 15, 17, 30),
    ]
    assert all(item["title"] == "City Council Meeting" for item in cancelled)


def test_council_start_end(council_items):
    assert council_items[0]["start"] == datetime(2026, 7, 7, 17, 30)
    assert council_items[0]["end"] is None
    assert council_items[10]["start"] == datetime(2026, 11, 19, 11, 0)
    assert council_items[10]["end"] == datetime(2026, 11, 19, 12, 0)


def test_council_status(council_items):
    assert council_items[0]["status"] == PASSED
    # Later on the frozen date, so still upcoming
    assert council_items[12]["start"] == datetime(2026, 12, 8, 17, 0)
    assert council_items[12]["status"] == TENTATIVE


def test_council_classification(council_items):
    assert all(item["classification"] == CITY_COUNCIL for item in council_items)


def test_council_location(council_items):
    assert all(item["location"] == CITY_COUNCIL_CHAMBERS for item in council_items)


def test_council_source(council_items):
    assert council_items[0]["source"] == (
        "https://events.sunlandpark-nm.gov/publicmeetings/Detail/"
        "2026-07-07-1730-City-Council-Meeting"
    )


def test_council_links(council_items):
    detail = (
        "https://events.sunlandpark-nm.gov/publicmeetings/Detail/"
        "2026-07-07-1730-City-Council-Meeting/"
    )
    assert council_items[0]["links"] == [
        {"title": "Agenda", "href": detail + "acf94245-72ca-4950-96da-b4b1016495e4"},
        {
            "title": "Agenda Packet",
            "href": detail + "a53d1fd0-1473-4728-91aa-b4b101749066",
        },
        {"title": "Minutes", "href": detail + "c41c02b0-a2b3-44c4-9c91-b4b10166e722"},
        {
            "title": "Livestream / Recording Link",
            "href": "https://www.youtube.com/watch?v=JZXMnmTyW2M&t",
        },
    ]


def test_council_links_partial(council_items):
    # December 15, 2026 (cancelled): only an agenda and the livestream link
    assert [link["title"] for link in council_items[13]["links"]] == [
        "Agenda",
        "Livestream / Recording Link",
    ]


def test_council_all_day_and_description(council_items):
    for item in council_items:
        assert item["all_day"] is False
        assert item["description"] == ""
        assert item["time_notes"] == ""


# City Council: City Council Work Session


def test_work_session(work_session_items):
    assert len(work_session_items) == 1
    item = work_session_items[0]
    assert item["title"] == "City Council Work Session"
    assert item["start"] == datetime(2026, 8, 12, 21, 0)
    assert item["classification"] == CITY_COUNCIL
    assert item["status"] == PASSED
    assert [link["title"] for link in item["links"]] == [
        "Agenda",
        "Livestream / Recording Link",
    ]


# Planning and Zoning


def test_pz_count(pz_items):
    assert len(pz_items) == 10


def test_pz_titles(pz_items):
    assert pz_items[0]["title"] == "Planning and Zoning Meeting"
    assert pz_items[8]["title"] == "Planning and Zoning Special Meeting"


def test_pz_cancelled(pz_items):
    assert pz_items[3]["start"] == datetime(2026, 8, 26, 17, 30)
    assert pz_items[3]["title"] == "Planning and Zoning Meeting"
    assert pz_items[3]["status"] == CANCELLED


def test_pz_upcoming(pz_items):
    assert pz_items[9]["start"] == datetime(2026, 12, 9, 17, 30)
    assert pz_items[9]["status"] == TENTATIVE


def test_pz_classification(pz_items):
    assert all(item["classification"] == COMMISSION for item in pz_items)


def test_special_pz(special_pz_items):
    assert len(special_pz_items) == 1
    item = special_pz_items[0]
    assert item["title"] == "Special Planning and Zoning Meeting"
    assert item["start"] == datetime(2026, 8, 31, 17, 30)
    assert item["classification"] == COMMISSION


# Pagination, duplicates and error reporting


def test_pagination_requests_next_page():
    with freeze_time(FROZEN_TIME):
        spider = LascrucSunlandParkCityCouncilSpider()
        results = list(
            spider.parse(
                _response("lascruc_sunland_park_city_all_page_0.html", ""),
                category="",
                page=0,
            )
        )
    requests = [r for r in results if isinstance(r, Request)]
    assert len(requests) == 1
    assert parse_qs(urlparse(requests[0].url).query)["Page"] == ["1"]
    assert requests[0].cb_kwargs["page"] == 1
    assert requests[0].headers["User-Agent"] == spider.UA_HEADER.encode()


def test_no_next_page_on_last_page():
    with freeze_time(FROZEN_TIME):
        spider = LascrucSunlandParkCityCouncilSpider()
        results = list(
            spider.parse(
                _response("lascruc_sunland_park_city_all_page_0.html", ""),
                category="",
                page=1,
            )
        )
    assert not [r for r in results if isinstance(r, Request)]


def _run(spider, *pages):
    """Run the council spider's two category searches through parse or the
    errback. Each page is a (filename, category) pair, a response, or None for a
    failed request. Returns the meetings yielded."""
    with freeze_time(FROZEN_TIME):
        list(spider.start_requests())
        results = []
        for page in pages:
            if page is None:
                failure = MagicMock()
                failure.request.url = SEARCH_URL.format("x")
                results += spider._request_failed(failure)
            elif isinstance(page, tuple):
                filename, category = page
                results += list(
                    spider.parse(_response(filename, category), category=category)
                )
            else:
                results += list(spider.parse(page, category="x"))
    return [r for r in results if not isinstance(r, Request)]


COUNCIL_PAGE = (
    "lascruc_sunland_park_city_council.html",
    "Regular City Council Meeting",
)
WORK_SESSION_PAGE = (
    "lascruc_sunland_park_city_work_session.html",
    "City Council Work Session",
)
CAPTCHA_PAGE = HtmlResponse(
    url="https://events.sunlandpark-nm.gov/ReCaptcha?returnUrl=x",
    body=b"<html></html>",
)


def test_meetings_are_held_until_the_last_page():
    spider = _spider_with_crawler()
    with freeze_time(FROZEN_TIME):
        list(spider.start_requests())
        first = list(spider.parse(_response(*COUNCIL_PAGE), category=COUNCIL_PAGE[1]))
        last = list(
            spider.parse(_response(*WORK_SESSION_PAGE), category=WORK_SESSION_PAGE[1])
        )
    assert first == []
    assert len(last) == 15
    spider._on_spider_closed(spider, "finished")
    assert _reported(spider) == []


def _council_page_with(old, new):
    """The council fixture with its first occurrence of old replaced"""
    with open(join(FILES, "lascruc_sunland_park_city_council.html")) as f:
        body = f.read().replace(old, new, 1)
    return HtmlResponse(
        url=SEARCH_URL.format("x"), body=body.encode(), encoding="utf-8"
    )


def test_duplicate_meetings_are_skipped():
    spider = _spider_with_crawler()
    assert len(_run(spider, COUNCIL_PAGE, COUNCIL_PAGE)) == 14


def test_meetings_at_the_same_time_are_kept():
    # Give the Aug 12 work session the same start as the Oct 6 council meeting
    spider = _spider_with_crawler()
    work_session = HtmlResponse(
        url=SEARCH_URL.format("x"),
        body=open(join(FILES, WORK_SESSION_PAGE[0]), "rb")
        .read()
        .replace(b"August 12, 2026 9:00 pm", b"October 6, 2026 5:30 pm", 1),
        encoding="utf-8",
    )
    items = _run(spider, COUNCIL_PAGE, work_session)
    same_time = [i for i in items if i["start"] == datetime(2026, 10, 6, 17, 30)]
    assert sorted(i["title"] for i in same_time) == [
        "City Council Meeting",
        "City Council Work Session",
    ]


@pytest.mark.parametrize(
    "pages",
    [
        (COUNCIL_PAGE, CAPTCHA_PAGE),
        (CAPTCHA_PAGE, WORK_SESSION_PAGE),
        (COUNCIL_PAGE, None),
        (None, WORK_SESSION_PAGE),
    ],
    ids=["captcha-last", "captcha-first", "failed-last", "failed-first"],
)
def test_incomplete_run_yields_nothing(pages):
    spider = _spider_with_crawler()
    assert _run(spider, *pages) == []
    spider._on_spider_closed(spider, "finished")
    errors = _reported(spider)
    assert len(errors) == 1
    assert "all withheld" in str(errors[0])


def test_layout_change_yields_nothing():
    spider = _spider_with_crawler()
    new_site = HtmlResponse(
        url=SEARCH_URL.format("x"), body=b"<html><body>New site</body></html>"
    )
    assert _run(spider, COUNCIL_PAGE, new_site) == []


@pytest.mark.parametrize(
    "date_text",
    [
        "Sometime in July",
        "November 31, 2026 5:30 pm",
        "July 7, 2026 5:30 pm - 13:00 pm",
    ],
    ids=["no-date", "invalid-day", "invalid-end"],
)
def test_unparsable_row_yields_nothing(date_text):
    spider = _spider_with_crawler()
    response = _council_page_with("July 7, 2026 5:30 pm", date_text)
    assert _run(spider, response, WORK_SESSION_PAGE) == []
    # The rest of the page is still read
    assert spider._rows_seen == 15
    assert spider._meetings_parsed == 14
    spider._on_spider_closed(spider, "finished")
    assert "1 row(s) could not be parsed" in str(_reported(spider)[0])


def _spider_with_crawler(spider_class=LascrucSunlandParkCityCouncilSpider):
    spider = spider_class()
    spider.crawler = MagicMock()
    return spider


def _reported(spider):
    calls = spider.crawler.signals.send_catch_log.call_args_list
    return [call.kwargs["failure"].value for call in calls]


def test_captcha_page_is_reported():
    spider = _spider_with_crawler()
    response = HtmlResponse(
        url="https://events.sunlandpark-nm.gov/ReCaptcha?returnUrl=x",
        body=b"<html></html>",
    )
    assert list(spider.parse(response, category="x")) == []
    spider._on_spider_closed(spider, "finished")
    errors = _reported(spider)
    assert len(errors) == 1
    assert isinstance(errors[0], SunlandParkSourceError)
    assert "1 reCAPTCHA page(s)" in str(errors[0])
    assert "0 meetings parsed" in str(errors[0])


def test_layout_change_is_reported():
    spider = _spider_with_crawler()
    response = HtmlResponse(
        url=SEARCH_URL.format("x"), body=b"<html><body>New site</body></html>"
    )
    assert list(spider.parse(response, category="x")) == []
    spider._on_spider_closed(spider, "finished")
    errors = _reported(spider)
    assert len(errors) == 1
    assert (
        "page layout changed (1 page(s) without the search form, "
        "0 row(s) could not be parsed)"
    ) in str(errors[0])


def test_layout_problems_are_one_report_line():
    spider = _spider_with_crawler()
    spider._layout_errors = 2
    spider._rows_skipped = 3
    spider._meetings_parsed = 5
    spider._on_spider_closed(spider, "finished")
    errors = _reported(spider)
    assert len(errors) == 1
    assert str(errors[0]).startswith(
        "lascruc_sunland_park_city_council: page layout changed (2 page(s) "
        "without the search form, 3 row(s) could not be parsed) ("
    )


def test_failed_request_is_reported():
    spider = _spider_with_crawler()
    failure = MagicMock()
    failure.request.url = SEARCH_URL.format("x")
    spider._request_failed(failure)
    spider._on_spider_closed(spider, "finished")
    assert "1 failed request(s)" in str(_reported(spider)[0])


def test_healthy_run_is_not_reported():
    spider = _spider_with_crawler()
    with freeze_time(FROZEN_TIME):
        list(
            spider.parse(
                _response(
                    "lascruc_sunland_park_city_council.html",
                    "Regular City Council Meeting",
                ),
                category="Regular City Council Meeting",
            )
        )
    spider._on_spider_closed(spider, "finished")
    assert _reported(spider) == []
