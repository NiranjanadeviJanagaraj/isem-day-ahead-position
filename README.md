I-SEM day-ahead position

A Python tool that answers the daily question for a thermal generator in the Irish Single Electricity Market (I-SEM): for tomorrow, how much power should each unit sell, and how much gas and carbon do we need to buy?

It reads the SEMOpx day-ahead auction prices, compares them with each unit's running cost, decides which units should start, and produces a dashboard of sell and buy volumes for the day. It works for any set of SEM units listed in units.csv.

Example portfolio: TTEP's three all-island thermal plants (Tynagh, Ballylumford and Kilroot), with unit sizes from SEMO's public Registered Capacity report.

<!-- After your first run, copy output/<day>/position.png to docs/ and uncomment: ![Day-ahead price against cost, and sell volume by plant](docs/position.png) -->
What the dashboard shows

For one delivery day:

Totals for the day: power to sell (MWh), gas to buy (MWh), carbon to buy (t CO₂), and the expected gross margin.
Price against cost: the ROI-DA and NI-DA day-ahead prices for each half-hour, with each unit's marginal cost as a line. A unit is in the money when the price is above its line.
Sell volume by plant: stacked MW for each half-hour, with a hover tooltip.
Unit table: run hours, MWh, gas, carbon and margin for each unit, plus the decision and why. For example, "stay off: spread too short to pay for a start".

dashboard.html is a single file with no dependencies. It opens in any browser, supports dark mode, and can be hosted on GitHub Pages. The same data is saved as CSV for Power BI or Excel.

How it works
SEMOpx day-ahead results ─► ROI-DA / NI-DA prices + EUR/GBP rate ─┐
National Gas SAP (PUBOB603) ─► gas price, EUR/MWh ────────────────┼─► unit cost ─► start/stop
SEMO Registered Capacity (BM-003) ─► max MW per unit ─────────────┤    optimisation
units.csv ─► efficiency, start cost, min stable, min run time ────┘         │
                                                                            ▼
                                            sell MWh, gas MWh, carbon t, margin ─► dashboard + CSV
Prices. The script finds the day's SEMOpx day-ahead results file through the SEMO reports API. It reads the half-hourly EUR index prices for ROI-DA (used for Tynagh) and NI-DA (used for Ballylumford and Kilroot), plus the auction's EUR/GBP rate.
Gas. It takes the latest settled GB System Average Price (SAP) and converts it from p/kWh to EUR/MWh with the auction FX rate. SAP is published after each gas day, so this is a proxy for the day-ahead gas cost.
Running cost per unit:
marginal cost = (gas price + carbon price × 0.184 tCO₂/MWh) / efficiency + variable O&M
Start or stay off. For each unit, a small dynamic programme picks the on/off schedule with the best margin for the day. When on, the unit sells its maximum if the price is above its cost, otherwise its minimum stable output. A start costs a fixed amount, and once started the unit runs for at least its minimum up time. So a CCGT won't start for one good hour, but will run at minimum through a short midday dip rather than pay for a second start.
Buy volumes. Gas to buy = MWh sold ÷ efficiency. Carbon to buy = gas × 0.184 tCO₂ per MWh.

Unit sizes come from SEMO's monthly Registered Capacity report: Tynagh 404 MW, Ballylumford 247 + 247 + 101 MW, and Kilroot's two 350 MW flexible units. If that report can't be reached, the values in units.csv are used.

Run it
bash
python -m venv .venv            # Python 3.12 or newer
source .venv/bin/activate        # Windows Git Bash: source .venv/Scripts/activate
                                 # Windows cmd:      .venv\Scripts\activate
pip install -r requirements.txt
python run.py                    # latest day-ahead auction
python run.py --date 2026-12-01  # a specific delivery day
python run.py --carbon 82.5      # carbon price in EUR/t (default 85)

It writes the following to output/<delivery day>/:

File	Contents
dashboard.html	the interactive dashboard
position.png	static version of the two charts
position_by_period.csv	one row per unit per half-hour: price, cost, MW, MWh, gas, carbon, margin
unit_summary.csv	one row per unit for the day
raw/	the SEMOpx file used, so every price can be traced back
Tests
bash
pip install -r requirements-dev.txt
pytest

The 14 tests run offline. They cover parsing the real SEMOpx file layout (decimal commas, negative prices, sections to skip), the SEM trading day boundary at 23:00, gas price conversion, the cost formula, buy volumes, and the start/stop logic. For example, they check that a one-hour price spike doesn't pay for a start, and that a unit stays on through a dip when restarting would cost more.

Assumptions and limits
Unit costs are assumptions. The real heat rates, start costs and operating limits of these plants aren't public. units.csv holds typical values for a CCGT, a smaller gas unit and a flexible OCGT-type unit. Edit it to test other cases, or to model a different portfolio.
Modelled volumes. The output is what a simple cost-based model would sell and buy, not any company's actual bids or trades.
Standby units excluded. The distillate units at Ballylumford and Kilroot are standby plant and aren't modelled.
Gas price. SAP is a GB within-day price used as a proxy. A desk would use the day-ahead NBP price plus transport to Ireland.
Carbon price. The carbon price is an input. Set it from the latest EEX EU allowance auction. Northern Ireland generators stay in the EU ETS, so EU allowances apply to all three plants.
Day-ahead only. Intraday auctions, the balancing market and reserve payments aren't modelled. They're natural next steps.
Data sources
SEMOpx day-ahead market results (EA-001) and SEMO Registered Capacity (BM-003), via the SEMO reports API: https://reports.sem-o.com/api/v1/documents/static-reports
National Gas data portal, System Average Price "SAP, Actual Day" (PUBOB603): https://data.nationalgas.com