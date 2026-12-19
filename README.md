# AI Trading Bot

FastAPI + Jinja2 trading dashboard with a persistent FYERS service, resumable condition evaluation, and approval-gated execution.

## Safety

- Live orders are disabled by default.
- No order is sent without explicit per-order approval.
- Short option legs require protective hedges.
- Missing or stale data never counts as a passing condition.
- Backtests must use genuine historical option prices; no synthetic prices.

See the project documentation and `.env.example` before configuring credentials.
