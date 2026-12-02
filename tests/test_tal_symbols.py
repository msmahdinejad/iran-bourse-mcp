"""Closing-price-only (TAL) symbols such as خاذین3: absent from TSETMC's search, present in the market-watch feed."""

from __future__ import annotations

import pytest

from iran_bourse_mcp.client import UpstreamError
from iran_bourse_mcp.resolver import Resolver, SymbolError
from iran_bourse_mcp.service import Bourse

TAL = {"lva": "خاذين3", "lvc": "سايپاآذين‌", "insCode": "67323019483083232", "insID": "IRO1AZIN0003", "cGrValCot": "G3", "flow": 1}
BASE = {"lva": "خاذين", "lvc": "سايپاآذين‌", "insCode": "42075223783409640", "insID": "IRO1AZIN0001", "cGrValCot": "N2", "flow": 1}


class FakeApi:
    def __init__(self, search_rows=(), feed=(TAL, BASE), feed_error=None):
        self.search_rows, self.feed, self.feed_error = list(search_rows), list(feed), feed_error

    async def search(self, query):
        return self.search_rows

    async def market_watch_all(self):
        if self.feed_error:
            raise self.feed_error
        return self.feed


async def test_a_tal_symbol_resolves_through_the_market_feed():
    inst = await Resolver(FakeApi()).resolve("خاذین3")  # Persian letters in, Arabic letters in the feed
    assert (inst.symbol, inst.ins_code, inst.isin, inst.board) == ("خاذین3", "67323019483083232", "IRO1AZIN0003", "G3")


async def test_persian_digits_and_zero_width_marks_do_not_matter():
    assert (await Resolver(FakeApi()).resolve("خاذین۳")).ins_code == "67323019483083232"


async def test_the_feed_is_a_fallback_only():
    other = {"lVal18AFC": "خاذین3", "lVal30": "x", "insCode": 999999999999999, "flow": 1}
    inst = await Resolver(FakeApi(search_rows=[other])).resolve("خاذین3")
    assert inst.ins_code == "999999999999999"  # the search result wins when there is one


async def test_unknown_symbol_still_fails_and_a_dead_feed_does_not_hide_the_error():
    with pytest.raises(SymbolError):
        await Resolver(FakeApi()).resolve("نامعلوم3")
    with pytest.raises(SymbolError):
        await Resolver(FakeApi(feed_error=UpstreamError("down"))).resolve("خاذین3")


async def test_search_symbol_lists_tal_instruments_when_the_search_finds_nothing():
    bourse = Bourse()
    bourse.api = FakeApi()
    bourse.resolver = Resolver(bourse.api)
    out = await bourse.search_symbol("خاذین3")
    assert out["count"] == 1 and out["results"][0]["ins_code"] == "67323019483083232" and out["results"][0]["board"] == "G3"
    assert (await bourse.search_symbol("ندارد"))["count"] == 0
