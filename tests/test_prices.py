"""What a model call cost, from the tokens its provider charged for."""

from decimal import Decimal

import pytest

from app.entities import prices
from app.entities.model import ModelName, Usage
from app.entities.prices import cost, search_cost


def test_a_cost_is_each_kind_of_token_times_its_price() -> None:
    usage = Usage(input=300, cache_read=3100, cache_write=0, output=85, thinking=20)

    # 300 at $0.10, 3,100 at $0.01 and 85 at $0.50, each for a million.
    assert cost("6 Luna", usage) == Decimal("0.0001035")


@pytest.mark.parametrize(
    ("model", "price"),
    [
        # Input, cache read, cache write and output, each for a million:
        ("6 Luna", "0.0007"),  # $0.10, $0.01, $0.125, $0.50
        ("6.1 Terra", "0.0065"),  # $1.00, $0.05, $1.25, $5.00
        ("6.1 Sol", "0.013"),  # $2.00, $0.10, $2.50, $10.00
        ("Haiku 5.5", "0.0007"),  # $0.10, $0.01, $0.125, $0.50
        ("Sonnet 5.5", "0.013"),  # $2, $0.10, $2.50, $10
        ("Opus 5.5", "0.026"),  # $4, $0.20, $5, $20
    ],
)
def test_every_model_on_offer_has_a_price(model: ModelName, price: str) -> None:
    usage = Usage(input=1000, cache_read=10_000, cache_write=2000, output=500)

    assert cost(model, usage) == Decimal(price)


def test_subqs_cached_input_is_a_tenth_of_its_input() -> None:
    usage = Usage(input=1000, cache_read=10_000, cache_write=0, output=500)

    # 1,000 at $0.10, 10,000 at $0.01 and 500 at $0.50, each for a million.
    assert cost("Savant 1.4", usage) == Decimal("0.00045")


@pytest.mark.parametrize(
    ("model", "price"),
    [
        # Input, cache read and output, each for a million, from the gateway's catalog:
        ("Gemini 3.6 Flash", "0.003375"),  # $0.75, $0.075, $3.75
        ("Kimi K2.5", "0.0027"),  # $0.60, $0.06, $3.00
        ("DeepSeek V4 Pro", "0.00462"),  # $1.32, $0.132, $3.96
    ],
)
def test_vercels_models_are_priced_as_the_gateway_publishes_them(
    model: ModelName, price: str
) -> None:
    usage = Usage(input=1000, cache_read=10_000, cache_write=0, output=500)

    assert cost(model, usage) == Decimal(price)


def test_a_vercel_request_that_wrote_to_a_cache_has_no_cost() -> None:
    # The gateway reports no cache writes, and no price is kept for one.
    wrote = Usage(input=10, cache_read=0, cache_write=40, output=10)

    assert cost("Kimi K2.5", wrote) is None


def test_thinking_is_part_of_the_output_and_not_charged_twice() -> None:
    quiet = Usage(input=0, cache_read=0, cache_write=0, output=100)
    thought = Usage(input=0, cache_read=0, cache_write=0, output=100, thinking=60)

    assert cost("6 Luna", thought) == cost("6 Luna", quiet)


def test_tokens_written_to_a_cache_have_their_own_price() -> None:
    usage = Usage(input=0, cache_read=0, cache_write=100_000, output=0)

    # 100,000 at $0.125 for a million.
    assert cost("6 Luna", usage) == Decimal("0.0125")


def test_a_call_with_no_usage_has_no_cost() -> None:
    assert cost("6 Luna", None) is None


def test_a_model_with_no_price_has_no_cost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(prices._PRICES, "Opus 5.5")

    assert cost("Opus 5.5", Usage(input=10, cache_read=0, cache_write=0, output=10)) is None


@pytest.mark.parametrize(
    ("model", "at", "price_at", "price_over"),
    [
        # OpenAI's above 272K. 272,000 sent: 200,000 at $0.10, 71,000 at $0.01, 1,000 at
        # $0.125, 10 at $0.50. One more: 200,000 at $0.20, 71,001 at $0.02, 1,000 at
        # $0.25, 10 at $0.75.
        ("6 Luna", Usage(200_000, 71_000, 1000, 10), "0.02084", "0.04167752"),
        # Haiku's above 100,000. 100,000 sent: 90,000 at $0.10, 9,000 at $0.01, 1,000 at
        # $0.125, 100 at $0.50. One more: 90,000 at $0.50, 9,001 at $0.05, 1,000 at
        # $0.625, 100 at $2.50.
        ("Haiku 5.5", Usage(90_000, 9000, 1000, 100), "0.009265", "0.04632505"),
    ],
)
def test_a_whole_request_is_charged_more_above_the_long_threshold(
    model: ModelName, at: Usage, price_at: str, price_over: str
) -> None:
    over = Usage(at.input, at.cache_read + 1, at.cache_write, at.output)

    assert cost(model, at) == Decimal(price_at)
    assert cost(model, over) == Decimal(price_over)


def test_sonnet_keeps_one_price_for_a_long_request() -> None:
    usage = Usage(input=900_000, cache_read=0, cache_write=0, output=1000)

    # 900,000 at $2 and 1,000 at $10, each for a million.
    assert cost("Sonnet 5.5", usage) == Decimal("1.81")


def test_a_request_longer_than_the_prices_cover_has_no_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    short_only = prices._price(prices._OPENAI, ("0.10", "0.01", "0.125", "0.50"), 272_000)
    monkeypatch.setitem(prices._PRICES, "6 Luna", short_only)
    long = Usage(input=200_000, cache_read=72_001, cache_write=0, output=10)

    assert cost("6 Luna", long) is None


def test_writing_to_a_cache_with_no_price_for_it_has_no_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_write = prices._price(prices._ANTHROPIC, ("0.10", "0.01", None, "0.50"))
    monkeypatch.setitem(prices._PRICES, "Haiku 5.5", no_write)
    wrote = Usage(input=10, cache_read=0, cache_write=40, output=10)
    read = Usage(input=10, cache_read=40, cache_write=0, output=10)

    assert cost("Haiku 5.5", wrote) is None
    # 10 at $0.10, 40 at $0.01 and 10 at $0.50, each for a million.
    assert cost("Haiku 5.5", read) == Decimal("0.0000064")


# ---- a web search


def test_openais_own_search_is_its_searches_and_the_tokens_of_its_model() -> None:
    # What the search read of the pages is input to the model that ran it.
    usage = Usage(input=3000, cache_read=5600, cache_write=0, output=200)
    tokens = cost("6 Luna", usage)

    # 3,000 at $0.10, 5,600 at $0.01 and 200 at $0.50, each for a million: $0.000456.
    assert tokens == Decimal("0.000456")
    # Two searches at $10 for a thousand.
    assert search_cost("openai", 2, tokens=tokens) == Decimal("0.020456")


def test_openais_own_search_charges_no_more_for_its_results() -> None:
    assert search_cost("openai", 1, results=40) == Decimal("0.01")


def test_a_search_whose_tokens_cannot_be_priced_has_no_cost() -> None:
    # Unknown tokens, or a request longer than the prices cover.
    assert search_cost("openai", 1, tokens=cost("6 Luna", None)) is None


def test_a_long_search_is_costed_at_the_higher_prices() -> None:
    long = Usage(input=272_001, cache_read=0, cache_write=0, output=0)

    # 272,001 at $0.20 for a million, and one search at $10 for a thousand.
    assert search_cost("openai", 1, tokens=cost("6 Luna", long)) == Decimal("0.0644002")


@pytest.mark.parametrize(
    ("mode", "price"),
    [("turbo", "0.001"), ("fast", "0.001"), ("basic", "0.005"), ("advanced", "0.005")],
)
def test_parallels_search_has_a_price_for_each_mode(mode: str, price: str) -> None:
    assert search_cost(f"parallel {mode}", 1, results=5) == Decimal(price)


def test_parallel_charges_for_each_result_beyond_the_first_10_of_a_search() -> None:
    # $1 for a thousand searches, and $1 for a thousand results beyond 10 each.
    assert search_cost("parallel turbo", 1, results=10) == Decimal("0.001")
    assert search_cost("parallel turbo", 1, results=13) == Decimal("0.004")
    assert search_cost("parallel basic", 2, results=21) == Decimal("0.011")


def test_a_search_with_no_count_or_no_price_has_no_cost() -> None:
    assert search_cost("parallel turbo", None) is None
    assert search_cost("parallel ultra", 1) is None
