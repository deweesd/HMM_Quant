"""
Risk controls.

Pre-trade overlays (quant/risk/overlays.py) transform a strategy's target
weights using only information available at each decision time. Controls that
depend on the strategy's own equity path (drawdown brake, circuit breaker)
live in the engine, which is the only place that path exists.
"""
