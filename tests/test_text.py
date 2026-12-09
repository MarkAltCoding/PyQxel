"""Writing that code assembles."""

from app.core.text import tidy_name


def test_names_in_capitals_are_put_in_normal_case_keeping_acronyms() -> None:
    assert tidy_name("MICROSOFT CORP") == "Microsoft Corp"
    assert tidy_name("BANK OF AMERICA CORP /DE/") == "Bank of America Corp"
    # A web address the SEC splits in two is joined again, in capitals or not.
    assert tidy_name("AMAZON COM INC") == "Amazon.com Inc"
    assert tidy_name("Amazon Com Inc") == "Amazon.com Inc"
    assert tidy_name("COMCAST CORP") == "Comcast Corp"
    assert tidy_name("THE TRADE DESK INC") == "The Trade Desk Inc"
    assert tidy_name("SPDR S&P 500 ETF TRUST") == "SPDR S&P 500 ETF Trust"
    assert tidy_name("ALPHABET INC-CL A") == "Alphabet Inc-CL A"
    assert tidy_name("HSBC HOLDINGS PLC") == "HSBC Holdings PLC"
    assert tidy_name("AES CORP") == "AES Corp", "a short acronym stays"
    assert tidy_name("MCDONALDS CORP") == "McDonalds Corp"
    assert tidy_name("Apple Inc.") == "Apple Inc.", "a name in normal case is left alone"


def test_news_summaries_are_tidied() -> None:
    """A glued "Key Takeaways" label is dropped, a split dollar amount joined, and a
    summary a feed cut off at an abbreviation or inside a number ends with an ellipsis,
    while a real sentence's end is kept."""
    from app.core.text import tidy_summary

    assert (
        tidy_summary("Key TakeawaysTesla is worth $205. 26 billion at the Dec.")
        == "Tesla is worth $205.26 billion at the Dec…"
    )
    assert tidy_summary("It owns about 13.") == "It owns about 13…"
    assert tidy_summary("Sales rose in 2026.") == "Sales rose in 2026."
    assert tidy_summary("It sold the unit to Apple Inc.") == "It sold the unit to Apple Inc."
