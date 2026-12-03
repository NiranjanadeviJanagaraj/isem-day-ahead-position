




























"""Build the ISEM day-ahead position and dashboard for one delivery day.

    python run.py                          # latest published day-ahead auction
    python run.py --date 2026-12-01        # a specific delivery day
    python run.py --carbon 82.5            # set the carbon price in EUR/t

Outputs go to output/<delivery day>/.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from isem_da import dashboard
from isem_da import model
from isem_da import sources

ROOT = Path(__file__).parent
# Example value in line with late-2026 EUA levels. Set it from the latest
# EEX primary auction result when you run the model.
DEFAULT_CARBON_EUR_T = 85.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Day-ahead position from public data")
    parser.add_argument("--date", type=date.fromisoformat,
                        help="delivery day YYYY-MM-DD (default: latest auction)")
    parser.add_argument("--carbon", type=float, default=DEFAULT_CARBON_EUR_T,
                        help=f"EU carbon price in EUR/t (default {DEFAULT_CARBON_EUR_T})")
    parser.add_argument("--units", type=Path, default=ROOT / "units.csv",
                        help="unit assumptions file")
    return parser.parse_args()


def run(delivery: date | None, carbon_eur_t: float, units_path: Path) -> Path:
    da_url = sources.find_day_ahead_results(delivery)
    da_text = sources.http_get(da_url).decode("utf-8-sig")
    prices, gbp_per_eur = sources.parse_day_ahead_results(da_text)
    day = sources.delivery_day(prices)
    if delivery is not None and day != delivery:
        raise RuntimeError(f"Asked for {delivery} but the auction file covers {day}")

    out_dir = ROOT / "output" / day.isoformat()
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / da_url.rsplit("/", 1)[-1]).write_text(da_text, encoding="utf-8")

    gas_day, sap = sources.fetch_sap(day)
    gas_eur_mwh = model.gas_price_eur_mwh(sap, gbp_per_eur)

    try:
        capacity, capacity_date = sources.fetch_registered_capacity(day)
    except Exception as error:  # capacity is a refinement; fall back to config
        print(f"Registered capacity unavailable ({error}); using units.csv values")
        capacity, capacity_date = None, "n/a"

    units = model.apply_registered_capacity(model.load_units(units_path), capacity)
    position = model.build_position(units, prices, gas_eur_mwh, carbon_eur_t)
    summary = model.summarise_units(position, units)

    position.to_csv(out_dir / "position_by_period.csv", index=False)
    summary.to_csv(out_dir / "unit_summary.csv", index=False)
    inputs = {
        "delivery_day": day,
        "gas_day": gas_day,
        "sap_p_per_kwh": sap,
        "gas_eur_mwh": gas_eur_mwh,
        "carbon_eur_t": carbon_eur_t,
        "gbp_per_eur": gbp_per_eur,
    }
    (out_dir / "dashboard.html").write_text(
        dashboard.build_html(position, summary, inputs), encoding="utf-8"
    )
    dashboard.draw_png(position, summary, day.isoformat(), out_dir / "position.png")

    print(f"Delivery day {day}")
    print(f"Gas: SAP {sap:.3f} p/kWh (gas day {gas_day}) = EUR {gas_eur_mwh:.2f}/MWh; "
          f"carbon EUR {carbon_eur_t:.2f}/t; EUR/GBP {gbp_per_eur:.4f}")
    print(f"Capacity: SEMO Registered Capacity report {capacity_date}")
    columns = ["asset", "unit_name", "max_mw", "marginal_cost_eur_mwh", "running_hours",
               "sell_mwh", "gas_buy_mwh", "carbon_buy_t", "margin_eur", "decision"]
    print(summary[columns].round(1).to_string(index=False))
    print(f"\nPortfolio: sell {summary['sell_mwh'].sum():,.0f} MWh, "
          f"buy {summary['gas_buy_mwh'].sum():,.0f} MWh gas and "
          f"{summary['carbon_buy_t'].sum():,.0f} t carbon, "
          f"expected margin EUR {summary['margin_eur'].sum():,.0f}")
    print(f"Wrote {out_dir}")
    return out_dir


if __name__ == "__main__":
    args = parse_args()
    run(args.date, args.carbon, args.units)
