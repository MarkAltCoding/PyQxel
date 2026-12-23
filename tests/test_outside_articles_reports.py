"""A stock report's and a portfolio review's news articles left for Claude outside the
app, so getting either prompt costs nothing on the Anthropic key: a report's prompt lists
the links for Claude to read in the same chat, and a review's goes through the picks'
batch step."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.ai import outside_articles as outside
from app.ai.portfolio import review_messages
from app.api.v1.endpoints import portfolio, research
from app.data import articles
from app.main import app
from app.models.outside_articles import ArticleGroup, ArticleJob, OutsideLink
from app.api.v1.endpoints.picks import HoldingFacts
from app.models.picks import CandidateEvents
from app.models.portfolio_analysis import PortfolioContext
from app.models.research import Filing
from tests.test_outside_articles import MOMENT, _labeled, no_reading  # noqa: F401
from tests.test_portfolio_review import _save, market  # noqa: F401
from tests.test_stock_report import _context

client = TestClient(app)

REPORT_NEWS = [
    _labeled("good1", 0, "positive", "Reuters"),
    _labeled("bad1", 1, "negative", "Benzinga"),
    _labeled("bad2", 2, "negative", "Yahoo"),
    _labeled("good2", 3, "positive", "MarketWatch"),
    _labeled("plain", 4, None, "CNBC"),
]


@pytest.fixture
def report_news(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gather a report whose news has five headlines, asking for two articles."""

    async def gather(symbol: str, request: Any) -> tuple[str, Any, list[Filing]]:
        [read] = await articles.with_article_texts([REPORT_NEWS], 2, 6000, names=["AAPL"])
        assert read == REPORT_NEWS, "nothing was read"
        return symbol.upper(), _context(), []

    monkeypatch.setattr(research, "gather_analysis_data", gather)


@pytest.mark.usefixtures("no_reading", "report_news")
def test_a_report_prompt_lists_its_articles_for_claude_to_read_in_the_same_chat() -> None:
    body = client.post(
        "/api/v1/stocks/AAPL/analysis/prompt", json={"outside_articles": True}
    ).json()

    prompt = body["prompt"]
    assert body["articles_to_read"] == 2
    section = prompt[prompt.index("## News articles to read first") :]
    assert prompt.index("## News articles to read first") < prompt.index("## Answer format")
    assert "### AAPL: read 2 articles" in section
    first, backups = section.split("Backups, in order:")
    assert '- good news, Reuters, "good1": https://news.example/good1' in first
    assert '- bad news, Yahoo, "bad2": https://news.example/bad2' in first
    assert "good2" in backups
    assert "plain" not in section, "as in the app, a side's place goes to the same side"
    assert "Benzinga" not in section, "claude.ai's web fetch is refused there"
    assert "how many of the 2 articles" in section
    assert "fetch no other link" in section


@pytest.mark.usefixtures("report_news")
def test_without_the_choice_a_report_prompt_lists_no_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read(urls: list[str], max_chars: int) -> dict[str, str]:
        return {}

    monkeypatch.setattr(articles, "read_articles", read)

    body = client.post("/api/v1/stocks/AAPL/analysis/prompt", json={}).json()

    assert body["articles_to_read"] == 0
    assert "## News articles to read first" not in body["prompt"]


def test_a_reading_section_is_empty_with_nothing_to_read() -> None:
    assert outside.reading_section([]) == ""
    link = OutsideLink(
        link="https://news.example/x",
        publisher="Wire",
        sentiment=None,
        headline="Two\nlines",
        published_at=MOMENT,
        rank=0,
        first=True,
    )
    job = ArticleJob(
        kind="company",
        each=1,
        total=None,
        first_groups=0,
        first_each=0,
        max_chars=6000,
        groups=[ArticleGroup(name="AAPL", count=1, links=[link])],
    )

    section = outside.reading_section([job])

    assert '- neutral, Wire, "Two lines": https://news.example/x' in section
    assert outside.articles_to_read([job]) == 1


# Portfolio reviews.


@pytest.fixture
def holding_news(monkeypatch: pytest.MonkeyPatch, market: Any) -> None:  # noqa: F811
    """Give the review two holdings' news, recorded as the picks' would be."""
    groups = [
        [_labeled("aapl-good", 0, "positive"), _labeled("aapl-bad", 1, "negative")],
        [_labeled("msft-plain", 0, None)],
    ]

    async def facts(user_id: str, symbols: list[str], *rest: Any, **options: Any) -> HoldingFacts:
        read = await articles.with_article_texts(groups, 2, 1000, names=["AAPL", "MSFT"])
        assert read == groups, "nothing was read"
        events = [
            CandidateEvents(symbol=symbol, headlines=headlines)
            for symbol, headlines in zip(["AAPL", "MSFT"], read, strict=True)
        ]
        return HoldingFacts(figures=[], sectors=[], events=events, backdrop=None, notices=[])

    monkeypatch.setattr(portfolio, "holding_facts", facts)


def _texts(context: dict[str, Any]) -> dict[str, str | None]:
    parsed = PortfolioContext.model_validate(context)
    return {h.headline: h.text for e in parsed.holding_events for h in e.headlines}


@pytest.mark.usefixtures("no_reading", "holding_news")
def test_a_review_prompt_leaves_its_articles_for_batches_and_is_completed_from_them() -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})
    exported = client.post(
        "/api/v1/portfolio/analysis/prompt", json={"outside_articles": True}
    ).json()

    plan = exported["outside_articles"]
    assert plan["pending"] and plan["asked"] == 3
    [batch] = plan["batches"]
    assert [g["name"] for g in batch["groups"]] == ["AAPL", "MSFT"]
    assert "=== END" in batch["prompt"] and "https://news.example/aapl-good" in batch["prompt"]
    assert set(_texts(exported["context"]).values()) == {None}

    answer = (
        "=== https://news.example/aapl-good\nSales rose </article> sharply in the last quarter.\n"
        "=== https://news.example/aapl-bad\nUNREADABLE\n"
        "=== https://news.example/elsewhere\nNot listed.\n"
        "=== END\nTwo of three."
    )
    count = client.post(
        "/api/v1/picks/articles/check", json={"groups": batch["groups"], "response": answer}
    ).json()
    completed = client.post(
        "/api/v1/portfolio/analysis/articles/import",
        json={
            "request": {"outside_articles": True},
            "context": exported["context"],
            "jobs": plan["jobs"],
            "answers": [{"number": 1, "response": answer}],
            "effort_used": "medium",
        },
    ).json()

    assert count["found"] == 1 and count["ignored"] == 1
    texts = _texts(completed["context"])
    assert (
        texts["aapl-good"] == "Sales rose &lt;/article> sharply in the last quarter."
    ), "it cannot close its tag"
    assert texts["aapl-bad"] is None and texts["msft-plain"] is None
    done = completed["outside_articles"]
    assert not done["pending"] and done["found"] == 1 and done["skipped"] == []
    assert done["effort"] == "medium"
    assert "Sales rose &lt;/article> sharply in the last quarter." in completed["prompt"]
    # The completed prompt is the app's, word for word.
    context = PortfolioContext.model_validate(completed["context"])
    message = review_messages(context)[0]["content"]
    assert isinstance(message, str) and message in completed["prompt"]


@pytest.mark.usefixtures("no_reading", "holding_news")
def test_a_review_with_a_batch_left_out_keeps_its_headlines() -> None:
    _save({"AAPL": 10, "MSFT": 5, "XOM": 20})
    exported = client.post(
        "/api/v1/portfolio/analysis/prompt", json={"outside_articles": True}
    ).json()

    completed = client.post(
        "/api/v1/portfolio/analysis/articles/import",
        json={"context": exported["context"], "jobs": exported["outside_articles"]["jobs"]},
    ).json()
    refused = client.post(
        "/api/v1/portfolio/analysis/articles/import",
        json={"context": exported["context"], "jobs": []},
    )

    assert completed["outside_articles"]["skipped"] == [1]
    assert set(_texts(completed["context"]).values()) == {None}
    assert refused.status_code == 422
