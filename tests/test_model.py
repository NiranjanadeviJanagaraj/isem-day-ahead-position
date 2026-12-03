"""Offline tests. Fixtures copy the shape of the real SEMOpx, National Gas and SEMO data."""

import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from isem_da import dashboard, model, sources

TS = "2026-11-30T23:00:00Z;2026-11-30T23:30:00Z;2026-12-01T00:00:00Z"
DA_TEXT = "\n".join(
    [
        "Auction;SEM-DA",
        "Auction name;PWR-MRC-D+1",
        "FX rates",
        "EUR;GBP;0,83458521",
        "Market;NI-DA",
        "Index prices;30;EUR",
        TS,
        "178,94;174,94;177,55",
        "Index prices;30;GBP",
        TS,
        "149,34;146,00;148,18",
        "Market;ROI-DA",
        "Index prices;30;EUR",
        TS,
        "180,00;175,00;-5,25;",
        "Portfolio;SOMEONE",
        "Index prices;30;EUR",
        TS,
        "999;999;999",
    ]
)


def test_parse_day_ahead_reads_eur_index_prices_and_fx():
    prices, gbp_per_eur = sources.parse_day_ahead_results(DA_TEXT)
    assert gbp_per_eur == pytest.approx(0.83458521)
    ni = prices[prices["zone"] == "NI-DA"]["price_eur_mwh"].tolist()
    roi = prices[prices["zone"] == "ROI-DA"]["price_eur_mwh"].tolist()
    assert ni == [178.94, 174.94, 177.55]
    assert roi == [180.0, 175.0, -5.25]  # negative prices and trailing ; handled
    assert 999 not in prices["price_eur_mwh"].tolist()  # later sections ignored
    assert (prices["minutes"] == 30).all()


def test_delivery_day_handles_23_00_start_in_winter_and_summer():
    winter = pd.DataFrame({"start_utc": pd.to_datetime(["2026-11-30T23:00:00Z"], utc=True)})
    summer = pd.DataFrame({"start_utc": pd.to_datetime(["2026-06-30T22:00:00Z"], utc=True)})
    assert sources.delivery_day(winter) == date(2026, 12, 1)
    assert sources.delivery_day(summer) == date(2026, 7, 1)


def test_parse_sap_takes_latest_day_not_after_delivery():
    payload = json.dumps(
        [{"publicationId": "PUBOB603", "publications": [
            {"applicableFor": "2026-11-29T00:00:00", "value": "2.95"},
            {"applicableFor": "2026-11-30T00:00:00", "value": "3.05"},
            {"applicableFor": "2026-12-02T00:00:00", "value": "9.99"},
        ]}]
    ).encode()
    gas_day, value = sources.parse_sap(payload, date(2026, 12, 1))
    assert gas_day == date(2026, 11, 30)
    assert value == 3.05


def test_gas_price_conversion():
    # 3 p/kWh = 30 GBP/MWh; at 0.8 GBP per EUR that is 37.5 EUR/MWh.
    assert model.gas_price_eur_mwh(3.0, 0.8) == pytest.approx(37.5)


def test_marginal_cost_formula():
    cost = model.marginal_cost(gas_eur_mwh=40, carbon_eur_t=80, efficiency=0.5, vom=3)
    assert cost == pytest.approx((40 + 80 * model.GAS_EMISSION_FACTOR) / 0.5 + 3)


def _commit(prices, start_cost=10_000, min_up=1, cost=100.0):
    return model.optimise_commitment(
        np.array(prices, dtype=float), period_hours=1.0, cost=cost,
        max_mw=100, min_mw=50, start_cost=start_cost, min_up_periods=min_up,
    )


def test_unit_stays_off_when_price_below_cost():
    assert not _commit([90] * 6).any()


def test_short_spike_does_not_pay_for_a_start():
    # One hour at +50 EUR/MWh on 100 MW = 5,000 EUR, less than the 10,000 start.
    assert not _commit([90, 150, 90, 90]).any()


def test_long_profitable_block_starts_the_unit():
    running = _commit([90, 150, 150, 150, 90])
    assert running.tolist() == [False, True, True, True, False]


def test_minimum_up_time_keeps_unit_on_through_a_dip():
    # Without min up time the unit would drop out at the 95 hour; with 4 hours it can't.
    running = _commit([200, 200, 95, 200], start_cost=0, min_up=4)
    assert running.all()


def test_cheap_stay_on_beats_second_start():
    # One start and run through the dip: 4 x 10,000 - 2 x 250 - 15,000 = 24,500.
    # Two starts: 2 x (20,000 - 15,000) = 10,000. Staying on wins.
    running = _commit([200, 200, 95, 95, 200, 200], start_cost=15_000)
    assert running.all()


def test_start_too_expensive_for_whole_day():
    # 4 x 10,000 of spread can't pay a 50,000 start, so the unit stays off.
    assert not _commit([200, 200, 95, 95, 200, 200], start_cost=50_000).any()


def _units(capacity=None):
    frame = pd.DataFrame(
        [{"unit_id": "GU_1", "asset": "Tynagh", "zone": "ROI-DA", "unit_name": "TYC",
          "technology": "CCGT", "efficiency": 0.5, "min_stable_fraction": 0.5,
          "start_cost_eur": 0, "min_up_hours": 1, "vom_eur_mwh": 0, "fallback_max_mw": 400}]
    )
    return model.apply_registered_capacity(frame, capacity)


def test_registered_capacity_overrides_fallback():
    capacity = pd.DataFrame({"ResourceName": ["GU_1"], "RegisteredCapacity": [404.0]})
    units = _units(capacity)
    assert units.loc[0, "max_mw"] == 404
    assert units.loc[0, "capacity_source"] == "SEMO registered capacity"
    assert _units().loc[0, "capacity_source"] == "config fallback"


def test_buy_volumes_follow_sell_volumes():
    prices = pd.DataFrame(
        {"zone": "ROI-DA",
         "start_utc": pd.date_range("2026-11-30T23:00Z", periods=2, freq="30min"),
         "minutes": 30, "price_eur_mwh": [500.0, 500.0]}
    )
    units = _units()
    position = model.build_position(units, prices, gas_eur_mwh=40, carbon_eur_t=80)
    first = position.iloc[0]
    assert first["sell_mwh"] == pytest.approx(200)  # 400 MW for half an hour
    assert first["gas_buy_mwh"] == pytest.approx(400)  # / 0.5 efficiency
    assert first["carbon_buy_t"] == pytest.approx(400 * model.GAS_EMISSION_FACTOR)
    summary = model.summarise_units(position, units)
    assert summary.loc[0, "running_hours"] == pytest.approx(1.0)
    assert summary.loc[0, "decision"] == "run"


def test_dashboard_html_builds():
    prices = pd.DataFrame(
        {"zone": ["ROI-DA"] * 2,
         "start_utc": pd.date_range("2026-11-30T23:00Z", periods=2, freq="30min"),
         "minutes": 30, "price_eur_mwh": [20.0, 30.0]}
    )
    units = _units()
    position = model.build_position(units, prices, gas_eur_mwh=40, carbon_eur_t=80)
    summary = model.summarise_units(position, units)
    page = dashboard.build_html(position, summary, {
        "delivery_day": "2026-12-01", "gas_day": "2026-11-30", "sap_p_per_kwh": 3.0,
        "gas_eur_mwh": 36.0, "carbon_eur_t": 85.0, "gbp_per_eur": 0.83})
    assert "stay off: spread never positive" in page
    assert '"labels": ["23:00", "23:30"]' in page
