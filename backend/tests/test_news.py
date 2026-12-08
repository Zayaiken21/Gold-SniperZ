"""News sources: call budgets, unlimited sources, key handling and the release filter."""
import json

from goldsniperz.news import CallBudget, NewsService, SourceConfig, load_sources, parse_items


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def source(name="calendar", **kw):
    base = dict(name=name, url="https://example.test/api", items_path="events", title="title",
                time="time", impact="impact", currency="currency", poll_seconds=60,
                max_calls_per_minute=1, max_calls_per_day=None)
    base.update(kw)
    return SourceConfig(**base)


def reply(events):
    return json.dumps({"events": events})


def test_budget_per_minute_blocks_second_call_inside_the_minute():
    clock = Clock()
    budget = CallBudget(per_minute=1, per_day=None, clock=clock)
    assert budget.allow() is True
    assert budget.allow() is False
    clock.now += 61
    assert budget.allow() is True


def test_budget_per_day_caps_total_calls():
    clock = Clock()
    budget = CallBudget(per_minute=None, per_day=3, clock=clock)
    assert [budget.allow() for _ in range(4)] == [True, True, True, False]


def test_unlimited_budget_never_blocks():
    budget = CallBudget(per_minute=None, per_day=None, clock=Clock())
    assert all(budget.allow() for _ in range(500))


def test_service_skips_fetch_when_over_budget_and_counts_it():
    clock = Clock()
    calls = []

    def fetch(url):
        calls.append(url)
        return reply([])

    svc = NewsService([source(poll_seconds=0)], fetch=fetch, clock=clock)
    svc.poll_due()
    clock.now += 1  # poll is due again, but the one-per-minute budget is spent
    result = svc.poll_due()
    assert result == {"calendar": "rate_limited"}
    assert len(calls) == 1
    assert svc.public_status()[0]["skipped_rate_limit"] == 1


def test_high_impact_release_blocks_matching_symbol_only():
    clock = Clock()
    now = clock.now
    events = [
        {"title": "US CPI", "time": now + 300, "impact": "high", "currency": "USD"},
        {"title": "German ZEW", "time": now + 300, "impact": "HIGH", "currency": "EUR"},
        {"title": "Minor survey", "time": now + 300, "impact": "LOW", "currency": "USD"},
    ]
    svc = NewsService([source()], fetch=lambda url: reply(events), clock=clock)
    svc.poll_due()
    hit = svc.blocked("XAUUSD", now)
    assert hit is not None and hit.title == "US CPI"
    assert svc.blocked("EURJPY", now) is not None and svc.blocked("EURJPY", now).currency == "EUR"
    assert svc.blocked("GBPJPY", now) is None  # neither GBP nor JPY has an event


def test_block_window_respects_time():
    clock = Clock()
    svc = NewsService([source()], fetch=lambda url: reply(
        [{"title": "Later", "time": clock.now + 3 * 3600, "impact": "HIGH", "currency": "USD"}]),
        clock=clock)
    svc.poll_due()
    assert svc.blocked("XAUUSD", clock.now) is None


def test_unknown_currency_on_event_still_blocks_to_stay_safe():
    clock = Clock()
    svc = NewsService([source()], fetch=lambda url: reply(
        [{"title": "Unlabelled", "time": clock.now, "impact": "HIGH", "currency": ""}]), clock=clock)
    svc.poll_due()
    assert svc.blocked("XAUUSD", clock.now) is not None


def test_bad_items_are_skipped_not_fatal():
    cfg = source()
    items = parse_items({"events": [None, "junk", {"title": "", "time": 1}, {"title": "ok", "time": 5}]}, cfg)
    assert [i.title for i in items] == ["ok"]


def test_missing_key_disables_source_with_reason(tmp_path):
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([{"name": "paid", "url": "https://x.test/?key={key}",
                                 "api_key_env": "GS_TEST_NEWS_KEY"}]), encoding="utf-8")
    sources = load_sources(path, environ={})
    assert sources[0].enabled is False
    assert "GS_TEST_NEWS_KEY" in sources[0].disabled_reason


def test_key_is_substituted_but_never_exposed_in_status(tmp_path):
    path = tmp_path / "sources.json"
    path.write_text(json.dumps([{"name": "paid", "url": "https://x.test/?key={key}",
                                 "api_key_env": "GS_TEST_NEWS_KEY"}]), encoding="utf-8")
    sources = load_sources(path, environ={"GS_TEST_NEWS_KEY": "supersecretvalue"})
    assert "supersecretvalue" in sources[0].url
    svc = NewsService(sources, fetch=lambda url: (_ for _ in ()).throw(OSError("network down")),
                      clock=Clock())
    svc.poll_due()
    assert "supersecretvalue" not in json.dumps(svc.public_status())
    assert svc.public_status()[0]["last_error"] == "OSError"


def test_example_sources_file_loads_without_keys():
    from pathlib import Path
    example = Path(__file__).resolve().parent.parent / "news_sources.example.json"
    sources = load_sources(example, environ={})
    assert {s.name for s in sources} == {"economic-calendar", "headlines"}
    headlines = next(s for s in sources if s.name == "headlines")
    assert headlines.max_calls_per_minute is None  # unlimited, by configuration
