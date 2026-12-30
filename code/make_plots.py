# make_plots.py
# Rebuilds every figure and every number of the Phase 3 technical report
# from the raw CSV / JSON logs of one experiment session.
#
# Needs matplotlib (only for this script, the protocol itself uses the standard library):
#   pip install matplotlib
# Usage:
#   python make_plots.py results/20261219_000911_experiments --out plots
#
# Output: fig1_...png to fig6_...png and report_numbers.txt

import argparse
import csv
import glob
import json
import os
import random
import statistics as st

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

SCENARIOS = ["baseline", "delay50", "jitter", "burstloss"]
LABELS = {
    "baseline": "Baseline",
    "delay50": "Delay 50 ms",
    "jitter": "Jitter 40±20 ms",
    "burstloss": "Bursty loss",
}
CLIENTS = [1, 2, 3, 4]
WINDOW, BEST = 16, 8  # same values as client.py

BLUE, ORANGE = "#257de0", "#f47230"
INK, GRAY, GRID = "#191919", "#666666", "#e4e4e4"

plt.rcParams.update(
    {
        "font.family": ["Inter", "DejaVu Sans"],
        "font.size": 9,
        "axes.edgecolor": "#bdbdbd",
        "axes.labelcolor": GRAY,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.axisbelow": True,
        "axes.grid": True,
        "grid.color": GRID,
        "grid.linewidth": 0.7,
        "xtick.color": GRAY,
        "ytick.color": GRAY,
        "text.color": INK,
        "legend.frameon": False,
        "savefig.dpi": 220,
        "savefig.bbox": "tight",
    }
)


# ---------------------------------------------------------------- helpers
def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def read_json(path):
    with open(path) as f:
        return json.load(f)


def percentile(values, p):
    values = sorted(values)
    return values[min(len(values) - 1, int(p * len(values)))]


def spread(values):
    return max(values) - min(values)


# ---------------------------------------------------------------- load one session
def load_run(rundir):
    run = {"name": os.path.basename(rundir), "events": {}, "sync": {}, "skew": {}}
    for c in CLIENTS:
        base = os.path.join(rundir, "client_%d_" % c)
        run["events"][c] = read_csv(base + "events.csv")
        run["sync"][c] = read_csv(base + "sync.csv")
        run["skew"][c] = read_json(base + "summary.json")["skew_ms"]
    run["packets"] = {0: read_csv(os.path.join(rundir, "server_packets.csv"))}
    for c in CLIENTS:
        run["packets"][c] = read_csv(os.path.join(rundir, "client_%d_packets.csv" % c))

    # commands[cmd][client] = real execution error in ms (real clock - target)
    run["commands"] = {}
    run["arrivals"] = {}  # the same, but for "execute when the packet arrives"
    for c in CLIENTS:
        for e in run["events"][c]:
            if e["status"] != "EXECUTED":
                continue
            cmd, target = int(e["cmd_seq"]), int(e["target_server_us"])
            error = (int(e["true_exec_us"]) - target) / 1000
            arrival = (int(e["rx_local_us"]) - target) / 1000 - run["skew"][c]
            run["commands"].setdefault(cmd, {})[c] = error
            run["arrivals"].setdefault(cmd, {})[c] = arrival
    return run


def divergences(runs, key="commands"):
    return [spread(x.values()) for r in runs for x in r[key].values() if len(x) > 1]


# ---------------------------------------------------------------- estimators (replay)
def best_of_window(samples, best):
    # samples = [(rtt, offset)], newest last. Average the `best` lowest-RTT samples.
    window = sorted(samples[-WINDOW:])
    keep = window[: max(1, round(len(window) * best / WINDOW))]
    return sum(o for r, o in keep) / len(keep)


ESTIMATORS = [
    ("Newest sample only", lambda s: s[-1][1]),
    ("Mean of last 16", lambda s: best_of_window(s, 16)),
    ("Lowest RTT of last 16", lambda s: best_of_window(s, 1)),
    ("CDDAP: best 8 of 16", lambda s: best_of_window(s, BEST)),
]


def replay(runs, estimator):
    # Feed the logged sync samples to another estimator and see what offset
    # error it would have had at each real execution time.
    divs, errors = [], []
    for r in runs:
        per_cmd = {}
        for c in CLIENTS:
            sync = [
                (
                    int(s["local_time_us"]),
                    float(s["rtt_ms"]),
                    float(s["raw_offset_ms"]) + r["skew"][c],
                )
                for s in r["sync"][c]
            ]
            for e in r["events"][c]:
                if e["status"] != "EXECUTED":
                    continue
                t = int(e["exec_local_us"])
                known = [(rtt, off) for when, rtt, off in sync if when < t]
                per_cmd.setdefault(int(e["cmd_seq"]), []).append(estimator(known))
        for x in per_cmd.values():
            divs.append(spread(x))
            errors += [abs(v) for v in x]
    return divs, errors


# ---------------------------------------------------------------- model (simulated)
def model_divergence(jitter_ms, trials=4000, seed=1):
    # Each direction gets delay = 40 + U(-J, +J). Four clients, best 8 of 16.
    rng = random.Random(seed)
    divs = []
    for i in range(trials):
        offsets = []
        for c in CLIENTS:
            samples = []
            for k in range(WINDOW):
                up = rng.uniform(-jitter_ms, jitter_ms)
                down = rng.uniform(-jitter_ms, jitter_ms)
                samples.append((up + down, (up - down) / 2))
            offsets.append(best_of_window(samples, BEST))
        divs.append(spread(offsets))
    return st.median(divs), percentile(divs, 0.95)


# ---------------------------------------------------------------- figures
def fig_divergence(data, out):
    # Every command is one dot; the bar is the median.
    fig, ax = plt.subplots(figsize=(6.6, 2.9))
    rng = random.Random(1)
    for i, sc in enumerate(SCENARIOS):
        d = [max(x, 0.001) for x in divergences(data[sc])]
        y = [i + rng.uniform(-0.26, 0.26) for x in d]
        ax.scatter(d, y, s=9, color=BLUE, alpha=0.35, linewidths=0)
        m = st.median(d)
        ax.plot([m, m], [i - 0.36, i + 0.36], color=INK, lw=2)
        ax.annotate(
            "median %.3f" % m if m < 1 else "median %.2f" % m,
            (m, i - 0.36),
            xytext=(0, 2),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=8,
        )
    ax.axvline(5, color=GRAY, lw=1.2, ls=(0, (5, 3)))
    ax.text(5.6, -0.72, "baseline limit 5 ms", color=GRAY, fontsize=8, va="center")
    ax.set_xscale("log")
    ax.set_xlim(0.0008, 60)
    ax.set_xticks([0.001, 0.01, 0.1, 1, 10], ["≤0.001", "0.01", "0.1", "1", "10"])
    ax.set_yticks(range(4), [LABELS[s] for s in SCENARIOS])
    ax.tick_params(axis="y", length=0, labelcolor=INK)
    ax.set_ylim(3.55, -0.95)
    ax.grid(axis="y", visible=False)
    ax.set_xlabel("Execution divergence per command (ms, log scale)")
    fig.savefig(os.path.join(out, "fig1_divergence_by_scenario.png"))
    plt.close(fig)


def fig_offset(run, client, out):
    fig, ax = plt.subplots(figsize=(6.6, 2.7))
    s = run["sync"][client]
    t0 = int(s[0]["local_time_us"])
    t = [(int(x["local_time_us"]) - t0) / 1e6 for x in s]
    raw = [float(x["raw_offset_ms"]) + run["skew"][client] for x in s]
    flt = [float(x["filtered_offset_ms"]) + run["skew"][client] for x in s]
    ax.axhline(0, color="#bdbdbd", lw=1)
    ax.scatter(t, raw, s=16, color=ORANGE, linewidths=0, label="Single SYNC sample")
    ax.plot(t, flt, color=BLUE, lw=2, label="Filtered estimate (best 8 of 16)")
    ax.set_xlabel("Time since the first SYNC (s)")
    ax.set_ylabel("Offset error (ms)")
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2, fontsize=8.5)
    fig.savefig(os.path.join(out, "fig2_offset_filter_jitter.png"))
    plt.close(fig)


def fig_jitter(data, levels, model, out):
    fig, ax = plt.subplots(figsize=(6.6, 2.8))
    med = [m[0] for m in model]
    p95 = [m[1] for m in model]
    ax.plot(levels, p95, color=ORANGE, lw=2, label="95th percentile")
    ax.plot(levels, med, color=BLUE, lw=2, label="Median")
    for sc, x in (("delay50", 0), ("jitter", 20)):
        d = divergences(data[sc])
        ax.scatter([x], [percentile(d, 0.95)], s=60, color=ORANGE, ec="white", zorder=3)
        ax.scatter([x], [st.median(d)], s=60, color=BLUE, ec="white", zorder=3)
    ax.annotate(
        "measured runs",
        (20, percentile(divergences(data["jitter"]), 0.95)),
        xytext=(-62, 14),
        textcoords="offset points",
        fontsize=8,
        arrowprops={"arrowstyle": "-", "color": GRAY, "lw": 0.8},
    )
    ax.set_xlim(-0.8, 41)
    ax.set_ylim(-0.6, None)
    ax.set_xlabel("netem jitter setting J (delay 40 ms ± J)")
    ax.set_ylabel("Divergence (ms)")
    ax.legend(
        loc="upper left", fontsize=8.5, title="Lines: simulated, dots: measured",
        title_fontsize=8.5, alignment="left",
    )
    fig.savefig(os.path.join(out, "fig3_divergence_vs_jitter.png"))
    plt.close(fig)


def grouped_dots(ax, rows, names):
    # rows = [(label, value_a, value_b)]: two dots per row joined by a line
    for i, (label, a, b) in enumerate(rows):
        ax.plot([a, b], [i, i], color="#cfcfcf", lw=2, zorder=1)
        ax.scatter([a], [i], s=60, color=BLUE, ec="white", zorder=3, label=names[0] if i == 0 else None)
        ax.scatter([b], [i], s=60, color=ORANGE, ec="white", zorder=3, label=names[1] if i == 0 else None)
    ax.set_yticks(range(len(rows)), [r[0] for r in rows])
    ax.set_ylim(len(rows) - 0.5, -0.5)
    ax.tick_params(axis="y", length=0, labelcolor=INK)
    ax.grid(axis="y", visible=False)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2, fontsize=8.5)


def fig_estimators(rows, out):
    fig, ax = plt.subplots(figsize=(6.6, 2.1))
    grouped_dots(ax, rows, ["Median", "95th percentile"])
    for i, (label, a, b) in enumerate(rows):
        for v in (a, b):
            ax.annotate("%.1f" % v, (v, i), xytext=(0, 6), textcoords="offset points", ha="center", fontsize=8)
    ax.set_xlim(0, None)
    ax.set_xlabel("Execution divergence in the jitter scenario (ms)")
    fig.savefig(os.path.join(out, "fig6_estimator_comparison.png"))
    plt.close(fig)


def fig_naive(rows, out):
    fig, ax = plt.subplots(figsize=(6.6, 2.1))
    grouped_dots(ax, rows, ["CDDAP", "Execute on arrival"])
    ax.set_xscale("log")
    ax.set_xlim(0.01, 150)
    ax.set_xticks([0.01, 0.1, 1, 10, 100], ["0.01", "0.1", "1", "10", "100"])
    ax.set_xlabel("95th percentile of execution divergence (ms, log scale)")
    fig.savefig(os.path.join(out, "fig5_cddap_vs_on_arrival.png"))
    plt.close(fig)


def fig_interval(points, out):
    fig, ax = plt.subplots(figsize=(6.6, 2.5))
    x = [i / 10 for i in range(0, 251)]
    ax.plot(x, [max(200, min(1000, 1000 / (1 + j / 5))) for j in x], color=GRAY, lw=1.5,
            label="Formula 1000 / (1 + stdev / 5 ms), limited to 200–1000 ms")
    for sc, color, name in (("other", BLUE, "Baseline, delay and loss runs"), ("jitter", ORANGE, "Jitter runs")):
        ax.scatter([p[0] for p in points[sc]], [p[1] for p in points[sc]], s=26, color=color,
                   ec="white", linewidths=0.6, zorder=3, label=name)
    ax.set_ylim(0, 1080)
    ax.set_xlim(-0.5, 25)
    ax.set_xlabel("RTT standard deviation in the client's window (ms)")
    ax.set_ylabel("Sync interval (ms)")
    ax.legend(loc="upper right", fontsize=8.5)
    fig.savefig(os.path.join(out, "fig4_adaptive_interval.png"))
    plt.close(fig)


# ---------------------------------------------------------------- loss accounting
def loss_numbers(runs):
    # Compare sent and received packets. SHUTDOWN copies are left out, because a
    # client closes its socket after the first copy it receives.
    sent = received = 0
    retx = recovered = duplicates = late = 0
    for r in runs:
        for side, packets in r["packets"].items():
            for p in packets:
                name, tx = p["msg_type"], p["direction"] == "TX"
                from_server = (side == 0) == tx
                if name == "DATA" and from_server:
                    continue
                if tx:
                    sent += 1
                else:
                    received += 1
                if side == 0 and tx and name == "EXECUTE_AT" and int(p["flags"]) & 1:
                    retx += 1
        for c in CLIENTS:
            for e in r["events"][c]:
                recovered += e["status"] == "EXECUTED" and e["retransmit_flag"] == "1"
                duplicates += e["status"] == "DUPLICATE_IGNORED"
                late += e["status"] == "MISSED_LATE"
    return sent, received, retx, recovered, duplicates, late


# ---------------------------------------------------------------- main
def main():
    parser = argparse.ArgumentParser(description="Figures of the CDDAP technical report")
    parser.add_argument("results", help="a results/<date_time>_experiments folder")
    parser.add_argument("--out", default="plots")
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)

    data = {}
    for sc in SCENARIOS:
        dirs = sorted(glob.glob(os.path.join(args.results, sc + "_run*")))
        if not dirs:
            raise SystemExit("no %s runs found in %s" % (sc, args.results))
        data[sc] = [load_run(d) for d in dirs]

    lines = []
    lines.append("scenario: divergence median / p95 / max, |error| median / p95 / max (ms)")
    for sc in SCENARIOS:
        d = divergences(data[sc])
        e = [abs(v) for r in data[sc] for x in r["commands"].values() for v in x.values()]
        lines.append("%-10s %.3f %.3f %.3f   %.3f %.3f %.3f  (%d commands, %d executions)" % (
            sc, st.median(d), percentile(d, 0.95), max(d),
            st.median(e), percentile(e, 0.95), max(e), len(d), len(e)))

    lines.append("\nexecute on arrival (replay): divergence median / p95 / max (ms)")
    naive = []
    for sc in SCENARIOS:
        d = divergences(data[sc])
        a = divergences(data[sc], "arrivals")
        lines.append("%-10s %.3f %.3f %.3f" % (sc, st.median(a), percentile(a, 0.95), max(a)))
        naive.append((LABELS[sc], percentile(d, 0.95), percentile(a, 0.95)))

    lines.append("\nestimators on the jitter samples (replay): divergence median / p95 / max, |error| p95")
    rows = []
    for name, f in ESTIMATORS:
        d, e = replay(data["jitter"], f)
        lines.append("%-24s %.2f %.2f %.2f   %.2f" % (name, st.median(d), percentile(d, 0.95), max(d), percentile(e, 0.95)))
        rows.append((name, st.median(d), percentile(d, 0.95)))

    lines.append("\nmodel (simulated): J, divergence median / p95 (ms)")
    levels = [0, 5, 10, 15, 20, 25, 30, 35, 40]
    model = [model_divergence(j) for j in levels]
    for j, m in zip(levels, model):
        lines.append("%2d  %.2f %.2f" % (j, m[0], m[1]))

    lines.append("\nper client: RTT stdev over the run (ms), median sync interval after the first 16 samples (ms)")
    points = {"jitter": [], "other": []}
    for sc in SCENARIOS:
        for r in data[sc]:
            for c in CLIENTS:
                s = r["sync"][c][WINDOW:]
                sd = st.pstdev(float(x["rtt_ms"]) for x in s)
                iv = st.median(int(x["interval_hint_ms"]) for x in s)
                points["jitter" if sc == "jitter" else "other"].append((sd, iv))
    for k in points:
        lines.append("%-7s stdev %.2f to %.2f, interval %.0f to %.0f" % (
            k, min(p[0] for p in points[k]), max(p[0] for p in points[k]),
            min(p[1] for p in points[k]), max(p[1] for p in points[k])))

    sent, received, retx, recovered, duplicates, late = loss_numbers(data["burstloss"])
    lines.append("\nbursty loss: sent %d, received %d, measured loss %.2f %%" % (
        sent, received, 100 * (1 - received / sent)))
    lines.append("EXECUTE_AT retransmissions %d = %d recovered + %d duplicates ignored; late dropped %d" % (
        retx, recovered, duplicates, late))

    fig_divergence(data, args.out)
    fig_offset(data["jitter"][0], 1, args.out)
    fig_jitter(data, levels, model, args.out)
    fig_estimators(rows, args.out)
    fig_naive(naive, args.out)
    fig_interval(points, args.out)

    with open(os.path.join(args.out, "report_numbers.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
