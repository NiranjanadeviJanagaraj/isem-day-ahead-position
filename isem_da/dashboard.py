"""Self-contained HTML dashboard and a static PNG for the README.

The HTML page has no external dependencies: data is embedded as JSON and the
charts are drawn as SVG by a small script, with hover tooltips. It opens in
any browser and can be hosted on GitHub Pages.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

IRISH_TIME = "Europe/Dublin"
# Categorical slots 1-3 of the validated reference palette, light mode.
ASSET_COLOURS = {"Tynagh": "#257de0", "Ballylumford": "#f47230", "Kilroot": "#00b894"}


def _chart_data(position: pd.DataFrame, summary: pd.DataFrame) -> dict:
    local = position["start_utc"].dt.tz_convert(IRISH_TIME)
    periods = sorted(local.unique())
    labels = [p.strftime("%H:%M") for p in periods]
    assets = list(dict.fromkeys(summary["asset"]))

    prices = (
        position.assign(local=local)
        .drop_duplicates(["zone", "local"])
        .pivot(index="local", columns="zone", values="price_eur_mwh")
        .reindex(periods)
    )
    sell = (
        position.assign(local=local)
        .groupby(["local", "asset"])["sell_mw"]
        .sum()
        .unstack()
        .reindex(index=periods, columns=assets)
        .fillna(0)
    )
    costs = (
        summary.assign(cost=summary["marginal_cost_eur_mwh"].round(0))
        .groupby("cost")["unit_name"]
        .apply(lambda names: ", ".join(names))
    )
    return {
        "labels": labels,
        "prices": {zone: prices[zone].round(2).tolist() for zone in prices.columns},
        "sell": {asset: sell[asset].round(1).tolist() for asset in assets},
        "costs": [{"value": float(cost), "units": units} for cost, units in costs.items()],
        "assets": assets,
        "colours": {asset: ASSET_COLOURS.get(asset, "#6a4ce2") for asset in assets},
    }


def _fmt(value: float, decimals: int = 0) -> str:
    return f"{value:,.{decimals}f}"


def build_html(position: pd.DataFrame, summary: pd.DataFrame, inputs: dict) -> str:
    data = _chart_data(position, summary)
    totals = {
        "sell": summary["sell_mwh"].sum(),
        "gas": summary["gas_buy_mwh"].sum(),
        "carbon": summary["carbon_buy_t"].sum(),
        "margin": summary["margin_eur"].sum(),
    }
    rows = "\n".join(
        "<tr>"
        f"<td><span class='swatch' style='background:{data['colours'][r.asset]}'></span>{html.escape(r.asset)}</td>"
        f"<td>{html.escape(r.unit_name)}</td>"
        f"<td class='num'>{_fmt(r.max_mw)}</td>"
        f"<td class='num'>{_fmt(r.marginal_cost_eur_mwh, 1)}</td>"
        f"<td class='num'>{_fmt(r.running_hours, 1)}</td>"
        f"<td class='num'>{_fmt(r.sell_mwh)}</td>"
        f"<td class='num'>{_fmt(r.gas_buy_mwh)}</td>"
        f"<td class='num'>{_fmt(r.carbon_buy_t)}</td>"
        f"<td class='num'>{_fmt(r.margin_eur)}</td>"
        f"<td>{html.escape(r.decision)}</td>"
        "</tr>"
        for r in summary.itertuples()
    )
    day = inputs["delivery_day"]
    return TEMPLATE.format(
        day=html.escape(str(day)),
        sell=_fmt(totals["sell"]),
        gas=_fmt(totals["gas"]),
        carbon=_fmt(totals["carbon"]),
        margin=_fmt(totals["margin"]),
        gas_day=html.escape(str(inputs["gas_day"])),
        sap=_fmt(inputs["sap_p_per_kwh"], 3),
        gas_eur=_fmt(inputs["gas_eur_mwh"], 2),
        carbon_price=_fmt(inputs["carbon_eur_t"], 2),
        fx=_fmt(inputs["gbp_per_eur"], 4),
        rows=rows,
        data=json.dumps(data).replace("</", "<\\/"),
    )


def spread_labels(values: list[float], min_gap: float) -> list[float]:
    """Label positions near each value, at least min_gap apart (input in any order)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    placed = [0.0] * len(values)
    last = None
    for i in order:
        y = values[i] if last is None else max(values[i], last + min_gap)
        placed[i] = last = y
    return placed


def draw_png(position: pd.DataFrame, summary: pd.DataFrame, day: str, path: Path) -> None:
    data = _chart_data(position, summary)
    x = range(len(data["labels"]))
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(11, 6.5), sharex=True,
                                      gridspec_kw={"height_ratios": [1, 1.1]})
    styles = {"ROI-DA": ("#191919", "-"), "NI-DA": ("#666666", "--")}
    for zone, values in data["prices"].items():
        colour, style = styles.get(zone, ("#191919", "-"))
        top.plot(x, values, color=colour, linestyle=style, linewidth=2, label=f"{zone} price")
    for cost in data["costs"]:
        top.axhline(cost["value"], color="#9c9c9c", linewidth=1, linestyle=":")
    low, high = top.get_ylim()
    for cost, label_y in zip(data["costs"], spread_labels([c["value"] for c in data["costs"]],
                                                          (high - low) * 0.06)):
        top.text(len(x) - 0.3, label_y, f" {cost['value']:.0f}: {cost['units']}", va="center",
                 fontsize=7, color="#666666")
    top.set_ylabel("EUR/MWh")
    top.set_title(f"Day-ahead price against unit marginal cost, {day}", fontsize=11, loc="left")
    top.legend(frameon=False, fontsize=8, loc="lower right", bbox_to_anchor=(1, 1.0), ncol=2)

    base = [0.0] * len(x)
    for asset in data["assets"]:
        values = data["sell"][asset]
        bottom.bar(x, values, bottom=base, color=data["colours"][asset], width=0.8,
                   edgecolor="white", linewidth=0.5, label=asset)
        base = [b + v for b, v in zip(base, values)]
    bottom.set_ylabel("Sell MW")
    bottom.set_title("Modelled day-ahead sell volume by plant", fontsize=11, loc="left")
    bottom.legend(frameon=False, fontsize=8, loc="lower right", bbox_to_anchor=(1, 1.0), ncol=3)
    ticks = list(x)[::4]
    bottom.set_xticks(ticks, [data["labels"][i] for i in ticks])
    bottom.set_xlabel("Irish time")
    for axis in (top, bottom):
        axis.grid(True, axis="y", alpha=0.3)
        axis.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.subplots_adjust(right=0.86)
    fig.savefig(path, dpi=140)
    plt.close(fig)


TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>I-SEM day-ahead position, {day}</title>
<style>
.viz-root {{
  color-scheme: light;
  --surface-1: #ffffff; --surface-2: #f6f6f6; --border: #e3e3e3;
  --text-primary: #191919; --text-secondary: #666666; --grid: #ececec;
  --price-roi: #191919; --price-ni: #666666; --cost: #9c9c9c;
}}
@media (prefers-color-scheme: dark) {{
  .viz-root {{
    color-scheme: dark;
    --surface-1: #191919; --surface-2: #232323; --border: #383838;
    --text-primary: #efefef; --text-secondary: #9c9c9c; --grid: #2c2c2c;
    --price-roi: #efefef; --price-ni: #9c9c9c; --cost: #6f6f6f;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; }}
.viz-root {{ background: var(--surface-1); color: var(--text-primary);
  font: 14px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; padding: 24px; max-width: 1180px; margin: 0 auto; }}
h1 {{ font-size: 22px; margin: 0 0 4px; }}
h2 {{ font-size: 15px; margin: 28px 0 8px; }}
.sub {{ color: var(--text-secondary); margin: 0 0 20px; }}
.tiles {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; }}
.tile {{ background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; }}
.tile .label {{ color: var(--text-secondary); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }}
.tile .value {{ font-size: 26px; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums; }}
.tile .unit {{ font-size: 13px; color: var(--text-secondary); font-weight: 400; }}
.inputs {{ color: var(--text-secondary); font-size: 13px; margin-top: 12px; }}
.chart {{ position: relative; }}
.chart svg {{ width: 100%; height: auto; display: block; }}
.legend {{ display: flex; gap: 16px; flex-wrap: wrap; font-size: 12px; color: var(--text-secondary); margin-bottom: 4px; }}
.legend span {{ display: inline-flex; align-items: center; gap: 6px; }}
.key {{ width: 12px; height: 12px; border-radius: 3px; display: inline-block; }}
.key.line {{ height: 2px; border-radius: 0; }}
.tooltip {{ position: absolute; pointer-events: none; background: var(--surface-1); border: 1px solid var(--border);
  border-radius: 6px; padding: 8px 10px; font-size: 12px; box-shadow: 0 2px 8px rgba(0,0,0,.12); display: none; white-space: nowrap; }}
.tooltip b {{ display: block; margin-bottom: 4px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; }}
th {{ color: var(--text-secondary); font-weight: 500; }}
td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
.swatch {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; }}
.note {{ color: var(--text-secondary); font-size: 12px; margin-top: 24px; }}
</style>
</head>
<body>
<main class="viz-root">
<h1>isem I-SEM day-ahead position</h1>
<p class="sub">Delivery day {day} · SEMOpx day-ahead prices · modelled with assumed unit costs</p>

<div class="tiles">
  <div class="tile"><div class="label">Power to sell</div><div class="value">{sell} <span class="unit">MWh</span></div></div>
  <div class="tile"><div class="label">Gas to buy</div><div class="value">{gas} <span class="unit">MWh</span></div></div>
  <div class="tile"><div class="label">Carbon to buy</div><div class="value">{carbon} <span class="unit">t CO₂</span></div></div>
  <div class="tile"><div class="label">Expected gross margin</div><div class="value">€{margin}</div></div>
</div>
<p class="inputs">Gas: SAP {sap} p/kWh for gas day {gas_day} = €{gas_eur}/MWh ·
Carbon: €{carbon_price}/t · EUR/GBP {fx} (SEMOpx auction rate)</p>

<h2>Day-ahead price against unit marginal cost</h2>
<div class="legend" id="price-legend"></div>
<div class="chart" id="price-chart"><div class="tooltip"></div></div>

<h2>Sell volume by plant</h2>
<div class="legend" id="sell-legend"></div>
<div class="chart" id="sell-chart"><div class="tooltip"></div></div>

<h2>Units</h2>
<table>
<thead><tr><th>Plant</th><th>Unit</th><th class="num">Max MW</th><th class="num">Cost €/MWh</th>
<th class="num">Run hours</th><th class="num">Sell MWh</th><th class="num">Gas MWh</th>
<th class="num">Carbon t</th><th class="num">Margin €</th><th>Decision</th></tr></thead>
<tbody>
{rows}
</tbody>
</table>

<p class="note">Volumes are what a simple cost-based model would sell and buy, not isem's actual trades.
Unit efficiencies, start costs and minimum run times are assumptions (see units.csv). Maximum MW comes
from SEMO's Registered Capacity report. Gas is priced at the latest settled GB System Average Price as a
day-ahead proxy. Sources: SEMOpx via the SEMO reports API; National Gas data portal.</p>
</main>

<script type="application/json" id="data">{data}</script>
<script>
(function () {{
  const d = JSON.parse(document.getElementById("data").textContent);
  const css = getComputedStyle(document.querySelector(".viz-root"));
  const v = (name) => css.getPropertyValue(name).trim();
  const W = 1100, H = 310, M = {{ top: 26, right: 150, bottom: 30, left: 56 }};
  const n = d.labels.length, iw = W - M.left - M.right, ih = H - M.top - M.bottom;
  const x = (i) => M.left + (i + 0.5) * iw / n;
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, parent) => {{
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }};
  const niceMax = (m) => {{ const p = Math.pow(10, Math.floor(Math.log10(m || 1))); return Math.ceil(m / p) * p; }};
  const fmt = (n, dp = 0) => n.toLocaleString("en-IE", {{ minimumFractionDigits: dp, maximumFractionDigits: dp }});

  function frame(container, yMin, yMax, unit) {{
    const svg = el("svg", {{ viewBox: `0 0 ${{W}} ${{H}}`, role: "img" }});
    container.insertBefore(svg, container.firstChild);
    const y = (val) => M.top + ih - (val - yMin) / (yMax - yMin) * ih;
    for (let k = 0; k <= 4; k++) {{
      const val = yMin + (yMax - yMin) * k / 4, yy = y(val);
      el("line", {{ x1: M.left, x2: M.left + iw, y1: yy, y2: yy, stroke: v("--grid") }}, svg);
      const t = el("text", {{ x: M.left - 8, y: yy + 4, "text-anchor": "end", "font-size": 11, fill: v("--text-secondary") }}, svg);
      t.textContent = fmt(val);
    }}
    const u = el("text", {{ x: M.left - 8, y: 11, "text-anchor": "end", "font-size": 11, fill: v("--text-secondary") }}, svg);
    u.textContent = unit;
    d.labels.forEach((label, i) => {{
      if (i % 4) return;
      const t = el("text", {{ x: x(i), y: H - 8, "text-anchor": "middle", "font-size": 11, fill: v("--text-secondary") }}, svg);
      t.textContent = label;
    }});
    return {{ svg, y }};
  }}

  function hover(container, svg, render) {{
    const tip = container.querySelector(".tooltip");
    const cross = el("line", {{ y1: M.top, y2: M.top + ih, stroke: v("--text-secondary"), "stroke-width": 1, visibility: "hidden" }}, svg);
    const hit = el("rect", {{ x: M.left, y: M.top, width: iw, height: ih, fill: "transparent" }}, svg);
    hit.addEventListener("mousemove", (ev) => {{
      const box = svg.getBoundingClientRect(), scale = W / box.width;
      const i = Math.max(0, Math.min(n - 1, Math.floor(((ev.clientX - box.left) * scale - M.left) / (iw / n))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      tip.innerHTML = render(i); tip.style.display = "block";
      const left = x(i) / scale, flip = left > box.width * 0.6;
      tip.style.left = (flip ? left - tip.offsetWidth - 12 : left + 12) + "px";
      tip.style.top = "8px";
    }});
    hit.addEventListener("mouseleave", () => {{ tip.style.display = "none"; cross.setAttribute("visibility", "hidden"); }});
  }}

  function legend(id, items) {{
    document.getElementById(id).innerHTML = items.map(([label, colour, line, dash]) =>
      `<span><i class="key${{line ? " line" : ""}}" style="background:${{dash ? "none" : colour}};${{dash ? `border-top:2px dashed ${{colour}};height:0` : ""}}"></i>${{label}}</span>`).join("");
  }}

  // Price chart: one y-axis in EUR/MWh; cost lines are on the same scale.
  (function () {{
    const container = document.getElementById("price-chart");
    const zones = Object.keys(d.prices);
    const all = zones.flatMap((z) => d.prices[z]).concat(d.costs.map((c) => c.value)).filter(Number.isFinite);
    const lo = Math.min(0, ...all), hi = niceMax(Math.max(...all) * 1.08);
    const {{ svg, y }} = frame(container, lo, hi, "€/MWh");
    const zoneStyle = {{ "ROI-DA": [v("--price-roi"), ""], "NI-DA": [v("--price-ni"), "6 4"] }};
    // Cost labels: start at each line and push apart (upwards) to stay 14px clear.
    const sorted = [...d.costs].sort((a, b) => a.value - b.value);
    let lastY = Infinity;
    sorted.forEach((c) => {{
      el("line", {{ x1: M.left, x2: M.left + iw, y1: y(c.value), y2: y(c.value), stroke: v("--cost"), "stroke-dasharray": "2 3" }}, svg);
      const labelY = Math.min(y(c.value), lastY - 14);
      lastY = labelY;
      const t = el("text", {{ x: M.left + iw + 6, y: labelY + 4, "font-size": 11, fill: v("--text-secondary") }}, svg);
      t.textContent = `${{fmt(c.value)}}: ${{c.units.length > 18 ? c.units.slice(0, 17) + "…" : c.units}}`;
    }});
    zones.forEach((z) => {{
      const pts = d.prices[z].map((p, i) => `${{x(i)}},${{y(p)}}`).join(" ");
      const [colour, dash] = zoneStyle[z] || [v("--price-roi"), ""];
      el("polyline", {{ points: pts, fill: "none", stroke: colour, "stroke-width": 2, "stroke-dasharray": dash, "stroke-linejoin": "round" }}, svg);
    }});
    legend("price-legend", zones.map((z) => [`${{z}} price`, (zoneStyle[z] || [v("--price-roi")])[0], true, z === "NI-DA"])
      .concat([["Unit marginal cost", v("--cost"), true, true]]));
    hover(container, svg, (i) => `<b>${{d.labels[i]}}</b>` +
      zones.map((z) => `${{z}}: €${{fmt(d.prices[z][i], 2)}}/MWh`).join("<br>"));
  }})();

  // Sell chart: stacked bars by plant, 2px surface gap between segments.
  (function () {{
    const container = document.getElementById("sell-chart");
    const totals = d.labels.map((_, i) => d.assets.reduce((s, a) => s + d.sell[a][i], 0));
    const hi = niceMax(Math.max(1, ...totals) * 1.05);
    const {{ svg, y }} = frame(container, 0, hi, "MW");
    const bw = iw / n - 3;
    d.labels.forEach((_, i) => {{
      let base = 0;
      d.assets.forEach((a) => {{
        const val = d.sell[a][i];
        if (val <= 0) return;
        const top = y(base + val), bottom = y(base);
        el("rect", {{ x: x(i) - bw / 2, y: top, width: bw, height: Math.max(0, bottom - top - 2), rx: 2,
          fill: d.colours[a] }}, svg);
        base += val;
      }});
    }});
    legend("sell-legend", d.assets.map((a) => [a, d.colours[a], false, false]));
    hover(container, svg, (i) => `<b>${{d.labels[i]}} · ${{fmt(totals[i])}} MW</b>` +
      d.assets.map((a) => `<i class="key" style="background:${{d.colours[a]}};margin-right:6px"></i>${{a}}: ${{fmt(d.sell[a][i])}} MW`).join("<br>"));
  }})();
}})();
</script>
</body>
</html>
"""
