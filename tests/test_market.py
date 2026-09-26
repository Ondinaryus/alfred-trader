from alfred_trader.market import BinancePublicMarketData


class StubBinance(BinancePublicMarketData):
    def _get_json(self, path, params):
        if path == "/ticker/24hr":
            return {"lastPrice": "123.45", "quoteVolume": "987654.32"}
        return [
            [
                index * 3_600_000,
                "100",
                "102",
                "99",
                "101",
                "500",
                (index + 1) * 3_600_000 - 1,
            ]
            for index in range(30)
        ]


def test_public_connector_returns_typed_market_data_without_credentials():
    result = StubBinance().fetch_market_data("btcusdt", "1h", limit=30)
    assert result.symbol == "BTCUSDT"
    assert result.latest_price == 123.45
    assert result.volume_24h == 987654.32
    assert len(result.candles) == 30
    assert result.candles[0].open == 100.0
