"""Fund profiles: how a fund's holdings are put together for the app and the reports."""


def test_a_companys_share_classes_count_as_one_holding() -> None:
    """Alphabet's Class A and Class C come together, largest first, under one name."""
    from app.data.funds import merge_share_classes
    from app.models.stock import FundHolding

    merged = merge_share_classes(
        [
            FundHolding(symbol="NVDA", name="NVIDIA Corp", weight=0.09),
            FundHolding(symbol="GOOGL", name="Alphabet Inc Class A", weight=0.04),
            FundHolding(symbol="AAPL", name="Apple Inc", weight=0.08),
            FundHolding(symbol="GOOG", name="ALPHABET INC-CL C", weight=0.038),
        ]
    )

    assert [(h.symbol, h.name, round(h.weight, 3)) for h in merged] == [
        ("NVDA", "NVIDIA Corp", 0.09),
        ("AAPL", "Apple Inc", 0.08),
        ("GOOGL", "Alphabet Inc (GOOGL, GOOG)", 0.078),
    ]
