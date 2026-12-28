"""Headless research figures. Use the same legend order across stages and policies."""

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import LineCollection
from matplotlib.dates import AutoDateLocator, ConciseDateFormatter
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator, PercentFormatter, StrMethodFormatter

from .metrics import drawdowns

INK = "#185688"
TEAL = "#008066"
GOLD = "#c55513"
COLORS = (INK, TEAL, GOLD, "#75549e", "#2279ae", "#ad3e67", "#65772e",
          "#9e7300", "#3e527b", "#0097aa", "#593842", "#525f63")
PATH_COLORS = ("#2966a3", "#248566", "#c26525", "#87559d", "#b44962", "#238494")
LABELS = {"strict": "Strict", "conservative_extended": "Conservative extended",
          "indicative_midpoint": "Indicative midpoint"}


def _name(key):
    return key.replace("_", " ").capitalize().replace("Cash secured", "Cash-secured")


def _percent(axis):
    axis.set_major_formatter(PercentFormatter(1, decimals=2))


def _money(axis):
    axis.set_major_formatter(StrMethodFormatter("{x:,.2f}"))


def _legend(ax, **options):
    ax.legend(frameon=False, fontsize=8, **options)


def _dates(ax):
    locator = AutoDateLocator(minticks=3, maxticks=8)
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(ConciseDateFormatter(locator))


class Charts:
    def __init__(self, directory, stage, policy, synthetic):
        directory.mkdir()
        self.directory = directory
        self.stage = stage
        self.policy = policy
        self.names = list(stage.portfolios)
        self.label = "Synthetic illustration" if synthetic else "Private research"
        self.dates = stage.dates

    def _page(self, title, detail="", *, underlying=False):
        fig = Figure(figsize=(9, 5.8), facecolor="white")
        FigureCanvasAgg(fig)
        stamp = f"{self.label}   |   {self.stage.name.capitalize()}   |   {self.dates[0]} – {self.dates[-1]}"
        if not underlying:
            stamp += f"   |   {LABELS[self.policy]}"
        fig.suptitle(title, y=.963, fontsize=12, weight="normal")
        fig.text(.5, .89, detail, ha="center", fontsize=9)
        fig.text(.5, .055, stamp, ha="center", fontsize=8)
        if not underlying:
            fig.text(.5, .023, "No early assignment. PM cash proxy and simplified collateral. "
                     "Covered call and collar omit dividends.", ha="center", fontsize=8)
        fig.subplots_adjust(left=.16, right=.95, bottom=.19, top=.835)
        return fig

    def _save(self, fig, key, grid="y"):
        for ax in fig.axes:
            ax.spines[["top", "right"]].set_visible(False)
            ax.tick_params(direction="out", length=3, labelsize=8)
            ax.set_axisbelow(True)
            ax.grid(axis=grid, color="#d5d5d5", linewidth=.45)
        fig.savefig(self.directory / f"{key}.png", dpi=300)
        fig.savefig(self.directory / f"{key}.pdf", dpi=300, metadata={"CreationDate": None})
        fig.clear()

    def history(self, metrics, policies):
        fig = self._page("Portfolio equity", "Independent accounts in USD. Lines break at missing marks.")
        fig.subplots_adjust(right=.71)
        ax = fig.subplots()
        for i, name in enumerate(self.names):
            book = self.stage.portfolios[name]
            ax.plot(self.dates, book.equity(self.policy), label=_name(name), color=COLORS[i],
                    lw=1.35, linestyle=("-", "--", "-.")[i // 4])
            self._individual(name, book, metrics[name])
        ax.set_ylabel("Equity (USD)")
        _money(ax.yaxis)
        _dates(ax)
        _legend(ax, loc="center left", bbox_to_anchor=(1.02, .5), labelspacing=1.05)
        self._save(fig, "equity")

        def column(key):
            return [metrics[name]["metrics"][key]["value"] for name in self.names]

        fig = self._page("Annualized risk and return",
                         "Each point pairs sample volatility with CAGR. Undefined pairs are marked in the key.")
        fig.subplots_adjust(right=.68)
        ax = fig.subplots()
        for i, (name, x, y) in enumerate(zip(self.names, column("annualized_volatility"),
                                              column("cagr"))):
            missing = x is None or y is None
            ax.scatter([] if missing else x, [] if missing else y, color=COLORS[i], s=70,
                       marker=("o", "s", "^")[i // 4], alpha=.85,
                       label=_name(name) + (" (n/a)" if missing else ""))
        _percent(ax.xaxis)
        _percent(ax.yaxis)
        ax.set(xlabel="Annualized volatility", ylabel="CAGR")
        _legend(ax, loc="center left", bbox_to_anchor=(1.02, .5), labelspacing=1)
        self._save(fig, "risk_return")
        self._comparison("ratios", "Risk-adjusted performance", "Zero risk-free rate and downside target",
                         [("Sharpe", column("sharpe")), ("Sortino", column("sortino"))])
        self._comparison("utilization", "Capital and collateral utilization",
                         "Share of initial funding across all sessions",
                         [(_name(f"{stat}_{item}"), column(f"{stat}_{item}_utilization"))
                          for item in ("capital", "collateral") for stat in ("average", "max")], True)
        self._comparison("policies_coverage", "Valuation coverage by policy",
                         f"Missing closes out of {len(self.dates):,} sessions. Zero means 100% coverage.",
                         [(LABELS[p], [len(self.dates) - rows[name]["observed"] for name in self.names])
                          for p, rows in policies.items()])
        for key, title in (("total_return", "Total return"),
                           ("annualized_volatility", "Annualized volatility")):
            self._comparison(f"policies_{key}", f"{title} by valuation policy",
                             "Same fills and settlements across all policies",
                             [(LABELS[p], [rows[name]["metrics"][key]["value"] for name in self.names])
                              for p, rows in policies.items()], True)

    def _comparison(self, key, title, detail, series, percent=False):
        counts = key == "policies_coverage"
        fig = self._page(title, detail if counts else detail + ". A missing marker means the statistic is undefined.")
        fig.subplots_adjust(left=.25, top=.78, bottom=.15)
        ax = fig.subplots()
        y = np.arange(len(self.names))
        ax.axvline(0, color="#999999", lw=.6, zorder=0)
        for i, (label, values) in enumerate(series):
            ax.scatter(np.asarray(values, dtype=float), y + (i-(len(series)-1)/2)*.18,
                       label=label, s=26, marker=("o", "s", "^", "D")[i], color=COLORS[i])
        ax.set_yticks(y, [_name(n) for n in self.names])
        ax.invert_yaxis()
        if counts:
            limit = max(1, max(max(values) for _, values in series))
            ax.set(xlim=(-limit * .03, limit * 1.03), xlabel="Missing valuations (sessions)")
            ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=8))
            fig.subplots_adjust(bottom=.19)
        if percent:
            _percent(ax.xaxis)
        _legend(ax, loc="lower left", bbox_to_anchor=(0, 1.005), ncols=len(series))
        self._save(fig, key, grid="x")

    def _individual(self, name, book, metrics):
        coverage = metrics["coverage"]
        note = (f"Coverage {coverage:.1%}   /   {metrics['eligible_returns']:,} daily returns"
                f"   /   {len(book.trades)} completed baskets")
        if coverage < 1:
            note += "   /   Intragap drawdowns may be larger"
        fig = self._page(_name(name), note)
        top, bottom = fig.subplots(2, sharex=True, height_ratios=[2, 1])
        y = book.equity(self.policy)
        depth, _ = drawdowns(book.initial, y)
        top.axhline(book.initial, color="#768a98", linestyle="--", lw=1, label="Initial equity")
        top.plot(self.dates, y, color=INK, lw=1, marker=".", ms=1.5)
        top.set_ylabel("Equity (USD)")
        _money(top.yaxis)
        _legend(top)
        bottom.fill_between(self.dates, -depth, color="#fae2d7")
        bottom.plot(self.dates, -depth, color=GOLD, lw=1, marker=".", ms=1.5)
        bottom.set_ylabel("Drawdown")
        _percent(bottom.yaxis)
        _dates(bottom)
        self._save(fig, name)

    def _bands(self, key, title, summary, detail, underlying=False):
        fig = self._page(title, detail, underlying=underlying)
        ax = fig.subplots()
        x = np.arange(len(summary["mean"]))
        ax.fill_between(x, summary["p05"], summary["p95"], color="#dbeaf3", label="5–95%")
        ax.fill_between(x, summary["p25"], summary["p75"], color="#96c4d5", label="25–75%")
        ax.plot(x, summary["mean"], color=INK, lw=1.8, label="Mean")
        ax.plot(x, summary["median"], color=GOLD, lw=1.6, ls="--", label="Median")
        if not underlying:
            ax.axhline(summary["median"][0], color="#555555", ls=":", lw=1.1,
                       label="Initial equity")
        _legend(ax, ncols=2)
        ax.set(xlabel="Simulated session", ylabel="Price (USD)" if underlying else "Equity (USD)")
        _money(ax.yaxis)
        self._save(fig, key)

    def _spaghetti(self, key, title, paths, detail, underlying=False):
        count = min(len(paths), len(PATH_COLORS))
        fig = self._page(title, f"{detail}. First {count} paths highlighted by index.",
                         underlying=underlying)
        ax = fig.subplots()
        x = np.arange(paths.shape[1])
        for start in range(0, len(paths), 500):
            group = paths[start:start + 500]
            points = np.stack((np.broadcast_to(x, group.shape), group), axis=-1)
            colors = [PATH_COLORS[i % len(PATH_COLORS)] for i in range(start, start + len(group))]
            ax.add_collection(LineCollection(points, colors=colors, linewidths=.2,
                                             alpha=max(.055, min(.6, 80/len(paths))),
                                             rasterized=True))
        ax.autoscale_view()
        # The dense layer blends colors. Trace a fixed subset above it without
        # looking at path outcomes or obscuring the distribution.
        for color, path in zip(PATH_COLORS, paths):
            ax.plot(x, path, color=color, lw=.75, alpha=.85)
        ax.set(xlabel="Simulated session", ylabel="Price (USD)" if underlying else "Equity (USD)")
        _money(ax.yaxis)
        self._save(fig, key)

    def gbm(self, paths, summary, fit):
        detail = (f"Physical GBM, {len(paths):,} paths, annual μ = {fit['mu']:.2%}, "
                  f"σ = {fit['sigma']:.2%}")
        self._spaghetti("gbm_all_paths", "Underlying price paths", paths, detail, True)
        self._bands("gbm_bands", "Underlying price distribution", summary,
                    detail + ", pointwise simulation bands", True)

    def bootstrap(self, name, paths, summary, pnl, dd, stats, length):
        note = f"Moving-block bootstrap, {len(pnl):,} paths, {length}-session blocks"
        self._spaghetti(name + "_all_paths", _name(name) + " portfolio paths", paths, note)
        self._bands(name + "_bands", _name(name) + " portfolio equity", summary,
                    note + ", pointwise simulation bands")
        probabilities = ", ".join(f"{k} {v:.2%}" for k, v in stats["probabilities"].items())
        fig = self._page(_name(name) + " terminal PnL",
                         f"{len(pnl):,} paths over {paths.shape[1]-1} sessions, {probabilities}")
        ax = fig.subplots()
        ax.hist(pnl, bins=50 if np.ptp(pnl) else 1, color=INK, edgecolor="white", linewidth=.45)
        ax.axvline(0, color="black", ls="--", lw=.9)
        ax.set(xlabel="Terminal PnL (USD)", ylabel="Paths")
        ax.xaxis.set_major_locator(MaxNLocator(6))
        _money(ax.xaxis)
        self._save(fig, name + "_terminal")
        fig = self._page(_name(name) + " maximum drawdown", note)
        ax = fig.subplots()
        ax.hist(dd, bins=50 if np.ptp(dd) else 1, color=TEAL, edgecolor="white", linewidth=.45)
        ax.set(xlabel="Maximum drawdown", ylabel="Paths")
        _percent(ax.xaxis)
        self._save(fig, name + "_drawdown")
