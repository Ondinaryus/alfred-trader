from alfred_trader.decision import make_trade_idea
from alfred_trader.domain import Action, MarketSnapshot


def snap(score: float) -> MarketSnapshot:
    return MarketSnapshot(
        symbol="TEST",
        price=100,
        technical_score=score,
        derivatives_score=score,
        news_score=score,
        social_score=score,
        volatility=0.02,
    )


def test_long_boundary():
    assert make_trade_idea(snap(70)).action == Action.LONG


def test_short_boundary():
    assert make_trade_idea(snap(30)).action == Action.SHORT


def test_wait_boundary():
    assert make_trade_idea(snap(50)).action == Action.WAIT


def test_directional_idea_has_stop_targets_and_expiry():
    idea = make_trade_idea(snap(70))
    assert idea.stop is not None and idea.stop < idea.entry
    assert len(idea.targets) == 3
    assert idea.signal_expiry is not None
