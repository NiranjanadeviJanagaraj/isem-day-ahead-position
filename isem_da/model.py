"""Unit costs, start/stop optimisation, and the resulting sell and buy volumes.

For each unit and each settlement period:

    marginal cost (EUR/MWh) = (gas price + carbon price x emission factor) / efficiency
                              + variable operating cost

When the unit is on it sells its maximum output if the price is above its
marginal cost, otherwise its minimum stable output. A start costs a fixed
amount, and once started the unit must run for its minimum up time. A small
dynamic programme picks the on/off schedule that maximises the day's gross
margin, so a unit only starts if the spread over the following hours pays for
the start.

Buy volumes follow from the sell volumes:

    gas to buy (MWh)  = power sold (MWh) / efficiency
    carbon to buy (t) = gas to buy (MWh) x emission factor
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

# tCO2 per MWh of natural gas on a gross calorific value basis, matching SAP,
# which is quoted per kWh gross. UK government conversion factors give about
# 0.18; 0.184 is used here.
GAS_EMISSION_FACTOR = 0.184

UNIT_COLUMNS = [
    "unit_id", "asset", "zone", "unit_name", "technology", "efficiency",
    "min_stable_fraction", "start_cost_eur", "min_up_hours", "vom_eur_mwh",
    "fallback_max_mw",
]


def load_units(path: Path) -> pd.DataFrame:
    units = pd.read_csv(path)
    missing = set(UNIT_COLUMNS) - set(units.columns)
    if missing:
        raise ValueError(f"{path} is missing columns {sorted(missing)}")
    return units


def apply_registered_capacity(units: pd.DataFrame, capacity: pd.DataFrame | None) -> pd.DataFrame:
    """Set max_mw from SEMO registered capacity, falling back to the config value."""
    units = units.copy()
    registered = {}
    if capacity is not None:
        registered = capacity.set_index("ResourceName")["RegisteredCapacity"].to_dict()
    units["max_mw"] = [
        registered.get(unit_id, fallback)
        for unit_id, fallback in zip(units["unit_id"], units["fallback_max_mw"])
    ]
    units["capacity_source"] = [
        "SEMO registered capacity" if unit_id in registered else "config fallback"
        for unit_id in units["unit_id"]
    ]
    units["min_mw"] = units["max_mw"] * units["min_stable_fraction"]
    return units


def gas_price_eur_mwh(sap_p_per_kwh: float, gbp_per_eur: float) -> float:
    """p/kWh to EUR/MWh: x10 gives GBP/MWh, divide by GBP per EUR."""
    return sap_p_per_kwh * 10 / gbp_per_eur


def marginal_cost(gas_eur_mwh: float, carbon_eur_t: float, efficiency: float, vom: float) -> float:
    return (gas_eur_mwh + carbon_eur_t * GAS_EMISSION_FACTOR) / efficiency + vom


def optimise_commitment(
    prices: np.ndarray,
    period_hours: float,
    cost: float,
    max_mw: float,
    min_mw: float,
    start_cost: float,
    min_up_periods: int,
    initially_on: bool = False,
) -> np.ndarray:
    """On/off schedule that maximises margin. Returns a boolean array.

    States: 0 is off; k = 1..U is on for k periods (capped at U, the minimum
    up time). A unit can only turn off once it reaches state U.
    """
    up = max(1, int(min_up_periods))
    n = len(prices)
    output = np.where(prices > cost, max_mw, min_mw)
    on_margin = (prices - cost) * output * period_hours

    value = np.full(up + 1, -math.inf)
    value[up if initially_on else 0] = 0.0
    previous = np.zeros((n, up + 1), dtype=int)

    for t in range(n):
        new = np.full(up + 1, -math.inf)
        choice = np.zeros(up + 1, dtype=int)
        # Off: stay off, or turn off after the minimum up time.
        for source in (0, up):
            if value[source] > new[0]:
                new[0], choice[0] = value[source], source
        # Start: off to on, paying the start cost.
        candidate = value[0] - start_cost + on_margin[t]
        if candidate > new[1]:
            new[1], choice[1] = candidate, 0
        # Keep running.
        for k in range(1, up + 1):
            target = min(k + 1, up)
            candidate = value[k] + on_margin[t]
            if candidate > new[target]:
                new[target], choice[target] = candidate, k
        value = new
        previous[t] = choice

    state = int(np.argmax(value))
    running = np.zeros(n, dtype=bool)
    for t in range(n - 1, -1, -1):
        running[t] = state > 0
        state = previous[t, state]
    return running


def build_position(
    units: pd.DataFrame,
    prices: pd.DataFrame,
    gas_eur_mwh: float,
    carbon_eur_t: float,
) -> pd.DataFrame:
    """One row per unit per settlement period, with sell and buy volumes."""
    rows = []
    for unit in units.itertuples(index=False):
        zone = prices[prices["zone"] == unit.zone].sort_values("start_utc")
        price = zone["price_eur_mwh"].to_numpy(dtype=float)
        hours = zone["minutes"].iloc[0] / 60
        cost = marginal_cost(gas_eur_mwh, carbon_eur_t, unit.efficiency, unit.vom_eur_mwh)
        running = optimise_commitment(
            price,
            hours,
            cost,
            unit.max_mw,
            unit.min_mw,
            unit.start_cost_eur,
            round(unit.min_up_hours / hours),
        )
        mw = np.where(running, np.where(price > cost, unit.max_mw, unit.min_mw), 0.0)
        mwh = mw * hours
        starts = running & ~np.concatenate([[False], running[:-1]])
        gas = mwh / unit.efficiency
        carbon = gas * GAS_EMISSION_FACTOR
        frame = pd.DataFrame(
            {
                "start_utc": zone["start_utc"].to_numpy(),
                "unit_id": unit.unit_id,
                "asset": unit.asset,
                "unit_name": unit.unit_name,
                "zone": unit.zone,
                "period_hours": hours,
                "price_eur_mwh": price,
                "marginal_cost_eur_mwh": cost,
                "spread_eur_mwh": price - cost,
                "running": running,
                "start": starts,
                "sell_mw": mw,
                "sell_mwh": mwh,
                "gas_buy_mwh": gas,
                "carbon_buy_t": carbon,
                "revenue_eur": mwh * price,
                "gas_cost_eur": gas * gas_eur_mwh,
                "carbon_cost_eur": carbon * carbon_eur_t,
                "vom_cost_eur": mwh * unit.vom_eur_mwh,
                "start_cost_eur": starts * unit.start_cost_eur,
            }
        )
        frame["margin_eur"] = frame["revenue_eur"] - frame[
            ["gas_cost_eur", "carbon_cost_eur", "vom_cost_eur", "start_cost_eur"]
        ].sum(axis=1)
        rows.append(frame)
    position = pd.concat(rows, ignore_index=True)
    position["start_utc"] = pd.to_datetime(position["start_utc"], utc=True)
    return position


def summarise_units(position: pd.DataFrame, units: pd.DataFrame) -> pd.DataFrame:
    """Daily totals per unit, in config order."""
    position = position.assign(running_hours=position["running"] * position["period_hours"])
    grouped = position.groupby("unit_id")
    summary = pd.DataFrame(
        {
            "starts": grouped["start"].sum(),
            "running_hours": grouped["running_hours"].sum(),
            "sell_mwh": grouped["sell_mwh"].sum(),
            "revenue_eur": grouped["revenue_eur"].sum(),
            "gas_buy_mwh": grouped["gas_buy_mwh"].sum(),
            "carbon_buy_t": grouped["carbon_buy_t"].sum(),
            "margin_eur": grouped["margin_eur"].sum(),
            "marginal_cost_eur_mwh": grouped["marginal_cost_eur_mwh"].first(),
            "best_spread_eur_mwh": grouped["spread_eur_mwh"].max(),
        }
    )
    summary["captured_price_eur_mwh"] = summary["revenue_eur"] / summary["sell_mwh"].where(
        summary["sell_mwh"] > 0
    )
    summary = units.set_index("unit_id")[
        ["asset", "unit_name", "technology", "zone", "max_mw", "capacity_source"]
    ].join(summary)
    summary["decision"] = [
        "run" if mwh > 0 else ("stay off: spread never positive" if spread <= 0
                               else "stay off: spread too short to pay for a start")
        for mwh, spread in zip(summary["sell_mwh"], summary["best_spread_eur_mwh"])
    ]
    return summary.reset_index()
