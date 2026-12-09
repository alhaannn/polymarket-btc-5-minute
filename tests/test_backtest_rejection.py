from polybot.backtest.engine import BacktestEngine
from polybot.backtest.loader import BacktestEvent, WindowData
from polybot.config import PolybotConfig, StrategyConfig
from polybot.strategy import BaseStrategy, EdgeStrategy, TradeSignal


class _RetryOnRejectStrategy(BaseStrategy):
    def __init__(self, config: StrategyConfig):
        super().__init__(config)
        self.window_start = 0
        self.strike_price_K = None
        self.has_traded = False
        self.rejections = 0
        self.cooldown_until = 0.0

    def reset_window(self, window_start: int, strike_price_K=None) -> None:
        self.window_start = window_start
        self.strike_price_K = strike_price_K
        self.has_traded = False
        self.cooldown_until = 0.0

    def on_order_rejected(self, signal_type: str, cooldown_sec: float = 0.0, current_ts: float = 0.0) -> None:
        self.rejections += 1
        self.has_traded = False
        self.cooldown_until = current_ts + cooldown_sec

    def on_tick(self, current_price, timestamp_sec, books, health=None):
        if self.has_traded or timestamp_sec < self.cooldown_until:
            return None
        elapsed = timestamp_sec - self.window_start
        if elapsed < 220.0:
            return None
        book = books.get("Up")
        ask = book.best_ask() if book else None
        if ask is None or ask < 0.85:
            return None
        self.has_traded = True
        return TradeSignal(
            slug=f"btc-updown-5m-{self.window_start}",
            side="Up",
            action="BUY",
            order_type="taker",
            price=ask,
            shares=5.0 / ask,
            cost_usd=5.0,
            fee_usd=0.0,
            elapsed_sec=elapsed,
            model_prob=0.95,
            expected_edge=0.05,
            timestamp_sec=timestamp_sec,
            trigger_prob=ask,
        )


def _book_evt(ts: float, up_ask: float, down_ask: float) -> BacktestEvent:
    return BacktestEvent(
        timestamp_sec=ts,
        event_type="market",
        payload={
            "raw": {
                "event_type": "book",
                "asset_id": "up_tok",
                "bids": [{"price": round(up_ask - 0.01, 3), "size": 500}],
                "asks": [{"price": up_ask, "size": 500}],
            }
        },
    )


def test_backtest_engine_invokes_on_order_rejected_for_taker_retry():
    ws = 1796800000
    events = [
        BacktestEvent(timestamp_sec=ws + 219.0, event_type="chainlink", payload={"price": 50020.0}),
        BacktestEvent(timestamp_sec=ws + 219.5, event_type="market", payload={"raw": {"event_type": "book", "asset_id": "down_tok", "bids": [{"price": 0.07, "size": 500}], "asks": [{"price": 0.08, "size": 500}]}}),
        _book_evt(ws + 220.0, 0.92, 0.08),
        # Adverse drop > 0.005 before 400ms fill -> taker BUY rejected
        _book_evt(ws + 220.5, 0.90, 0.10),
        # Stable re-entry after 1.0s cooldown
        _book_evt(ws + 222.0, 0.91, 0.09),
        _book_evt(ws + 222.5, 0.91, 0.09),
    ]
    win = WindowData(
        slug=f"btc-updown-5m-{ws}",
        window_start=ws,
        window_end=ws + 300,
        strike_price_K=50000.0,
        winner="Up",
        tokens={"Up": "up_tok", "Down": "down_tok"},
        events=events,
    )
    cfg = StrategyConfig(stake_usd=5.0, latency_ms=400, reject_adverse_price_drop=0.005)
    eng = BacktestEngine(PolybotConfig(strategy=cfg), eval_interval_sec=0.5)
    strat = _RetryOnRejectStrategy(cfg)
    trades = BacktestEngine.run_batch_window(win, [(eng, strat)])[0]
    assert strat.rejections == 1
    assert len(trades) == 1
    assert trades[0].entry_price == 0.91
    assert eng.execution.on_order_rejected is None  # restored cleanly after run_batch_window


def test_edge_strategy_does_not_define_on_order_rejected():
    assert not hasattr(EdgeStrategy(StrategyConfig()), "on_order_rejected")
