# run_experiments.py
# Runs the Phase 2 test scenarios. Each run = 1 server + 4 clients on 127.0.0.1.
#
#   baseline   no netem                  pass: divergence <= 5 ms
#   delay50    netem delay 50ms          pass: |exec - target| <= 15 ms
#   jitter     netem delay 40ms 20ms     pass: |exec - target| <= 25 ms
#   burstloss  netem loss 5% 10%         pass: every late packet dropped, no double execution
#   all        every client must execute every command (or drop it, if it was late)
#
# Usage (Linux / WSL2, needs sudo for tc and tcpdump):
#   sudo python3 run_experiments.py --pcap
#   sudo python3 run_experiments.py --scenario jitter --repeats 2 --pcap
#   python3 run_experiments.py --scenario baseline        (no sudo needed)
#
# Output: results/<date_time>_experiments/  (runs.csv, summary.csv, netem_commands.txt,
#         and one folder per run with all server and client logs)

import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
import time

SCENARIOS = {
    "baseline": {"netem": None, "check": "divergence", "limit_ms": 5},
    "delay50": {"netem": "delay 50ms", "check": "error", "limit_ms": 15},
    "jitter": {"netem": "delay 40ms 20ms", "check": "error", "limit_ms": 25},
    "burstloss": {"netem": "loss 5% 10%", "check": "late", "limit_ms": None},
}
ORDER = ["baseline", "delay50", "jitter", "burstloss"]
SKEWS_MS = [0, 150, -90, 400]  # wrong clock of clients 1, 2, 3, 4
HERE = os.path.dirname(os.path.abspath(__file__))
PYTHON = sys.executable


# ---------------------------------------------------------------- netem
def run_cmd(cmd, log=None):
    if log:
        log.write(" ".join(cmd) + "\n")
    try:
        return subprocess.run(cmd, capture_output=True, text=True).returncode
    except FileNotFoundError:  # no "tc" (for example on Windows)
        return 127


def netem_on(dev, spec, log):
    run_cmd(["tc", "qdisc", "del", "dev", dev, "root"])
    if (
        run_cmd(["tc", "qdisc", "add", "dev", dev, "root", "netem"] + spec.split(), log)
        != 0
    ):
        raise RuntimeError("tc failed (are you root? is netem available?)")


def netem_off(dev, log=None):
    run_cmd(["tc", "qdisc", "del", "dev", dev, "root"], log)


# ---------------------------------------------------------------- results of one run
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def read_json(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def evaluate(rundir, scenario, nclients, ncommands):
    commands = read_csv(os.path.join(rundir, "commands.csv"))
    server = read_json(os.path.join(rundir, "server_summary.json"))

    # real execution times (all processes run on one machine, so the real clock is shared)
    executed = {}  # cmd -> {client: (true_exec_us, target_us)}
    duplicates = 0
    summaries = []
    for cid in range(1, nclients + 1):
        for ev in read_csv(os.path.join(rundir, "client_%d_events.csv" % cid)):
            if ev["status"] == "EXECUTED":
                cmd = int(ev["cmd_seq"])
                executed.setdefault(cmd, {})
                if cid in executed[cmd]:
                    duplicates += 1
                executed[cmd][cid] = (
                    int(ev["true_exec_us"]),
                    int(ev["target_server_us"]),
                )
        s = read_json(os.path.join(rundir, "client_%d_summary.json" % cid))
        if s:
            summaries.append(s)

    # late-packet test: the late copy must NOT have been executed
    late_total = 0
    late_dropped = 0
    for row in commands:
        if row["late_injected_client"]:
            late_total += 1
            if int(row["late_injected_client"]) not in executed.get(
                int(row["cmd_seq"]), {}
            ):
                late_dropped += 1

    divergences = []
    errors = []
    for per_client in executed.values():
        times = [t for t, target in per_client.values()]
        if len(times) >= 2:
            divergences.append((max(times) - min(times)) / 1000)
        for t, target in per_client.values():
            errors.append((t - target) / 1000)
    reported = [float(r["divergence_ms"]) for r in commands if r["divergence_ms"]]
    offset_errors = [
        abs(s["offset_error_ms"])
        for s in summaries
        if s.get("offset_error_ms") is not None
    ]
    rtt_vars = [
        s["rtt_variance_ms2"]
        for s in summaries
        if s.get("rtt_variance_ms2") is not None
    ]

    m = {
        "commands": len(commands),
        "complete_commands": sum(1 for r in commands if int(r["executed"]) == nclients),
        "divergence_median_ms": statistics.median(divergences) if divergences else None,
        "divergence_max_ms": max(divergences) if divergences else None,
        "reported_divergence_median_ms": (
            statistics.median(reported) if reported else None
        ),
        "max_abs_error_ms": max(abs(e) for e in errors) if errors else None,
        "mean_error_ms": statistics.mean(errors) if errors else None,
        "deadline_miss_count": sum(s.get("deadline_miss_count", 0) for s in summaries),
        "late_injected": late_total,
        "late_dropped": late_dropped,
        "duplicate_exec": duplicates,
        "offset_error_max_ms": max(offset_errors) if offset_errors else None,
        "rtt_variance_ms2_mean": statistics.mean(rtt_vars) if rtt_vars else None,
        "exec_retransmissions": server.get("exec_retx"),
        "no_reply": server.get("no_reply_total"),
    }

    # every client must account for every command: executed, or dropped because late
    # (without the late-packet test, a drop is not allowed)
    executions = sum(len(per_client) for per_client in executed.values())
    accounted = executions
    if scenario == "burstloss":
        accounted += m["deadline_miss_count"]
    complete = len(commands) == ncommands and accounted == ncommands * nclients

    # pass / fail
    cfg = SCENARIOS[scenario]
    if not complete:
        ok = False
    elif cfg["check"] == "divergence":
        ok = (
            m["divergence_max_ms"] is not None
            and m["divergence_max_ms"] <= cfg["limit_ms"]
        )
    elif cfg["check"] == "error":
        ok = (
            m["max_abs_error_ms"] is not None
            and m["max_abs_error_ms"] <= cfg["limit_ms"]
        )
    else:
        ok = late_total > 0 and late_dropped == late_total and duplicates == 0
    m["result"] = "PASS" if ok else "FAIL"
    return m


# ---------------------------------------------------------------- one run
def one_run(args, scenario, k, seed, outroot, netem_log):
    rundir = os.path.join(outroot, "%s_run%d_seed%d" % (scenario, k, seed))
    os.makedirs(rundir, exist_ok=True)
    spec = SCENARIOS[scenario]["netem"]
    if spec and args.netem:
        netem_on(args.dev, spec, netem_log)

    # packet capture for runs 1 and 2
    tcpdump = None
    if args.pcap and k <= 2 and shutil.which("tcpdump"):
        pcap = os.path.join(rundir, "%s_run%d.pcap" % (scenario, k))
        tcpdump = subprocess.Popen(
            [
                "tcpdump",
                "-i",
                args.dev,
                "-U",
                "-w",
                pcap,
                "udp",
                "port",
                str(args.port),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        time.sleep(1)

    try:
        server_cmd = [
            PYTHON,
            os.path.join(HERE, "server.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
            "--outdir",
            rundir,
            "--clients",
            str(args.clients),
            "--commands",
            str(args.commands),
            "--seed",
            str(seed),
        ]
        if scenario == "burstloss":
            server_cmd += ["--late-test-ratio", str(args.late_test_ratio)]
        server_out = open(os.path.join(rundir, "server_stdout.txt"), "w")
        server = subprocess.Popen(
            server_cmd, stdout=server_out, stderr=subprocess.STDOUT
        )
        time.sleep(0.7)

        clients = []
        for i in range(args.clients):
            cid = i + 1
            cmd = [
                PYTHON,
                os.path.join(HERE, "client.py"),
                "--server",
                "127.0.0.1",
                "--port",
                str(args.port),
                "--id",
                str(cid),
                "--outdir",
                rundir,
                "--skew-ms",
                str(SKEWS_MS[i % 4]),
            ]
            out = open(os.path.join(rundir, "client_%d_stdout.txt" % cid), "w")
            clients.append(
                (subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT), out)
            )

        try:
            server.wait(timeout=args.commands * 3 + 120)
        except subprocess.TimeoutExpired:
            server.kill()
        server_out.close()
        for proc, out in clients:
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
            out.close()
    finally:
        if tcpdump:
            time.sleep(0.5)
            tcpdump.terminate()
        if spec and args.netem:
            netem_off(args.dev, netem_log)

    return rundir, evaluate(rundir, scenario, args.clients, args.commands)


def fmt(x):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return "%.3f" % x
    return str(x)


# ---------------------------------------------------------------- main
def main():
    parser = argparse.ArgumentParser(description="CDDAP Phase 2 experiments")
    parser.add_argument("--scenario", default="all", choices=["all"] + ORDER)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--commands", type=int, default=50)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--seed", type=int, default=1, help="run k uses seed + k - 1")
    parser.add_argument("--port", type=int, default=9999)
    parser.add_argument("--dev", default="lo")
    parser.add_argument("--late-test-ratio", type=float, default=0.1)
    parser.add_argument("--pcap", action="store_true", help="capture runs 1 and 2")
    parser.add_argument(
        "--no-netem",
        dest="netem",
        action="store_false",
        help="do not use tc (for example on Windows with Clumsy)",
    )
    args = parser.parse_args()

    if args.scenario == "all":
        scenarios = ORDER
    else:
        scenarios = [args.scenario]

    needs_netem = args.netem and any(SCENARIOS[s]["netem"] for s in scenarios)
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    if (needs_netem or args.pcap) and not is_root:
        print(
            "This needs root for tc/tcpdump. Run:  sudo python3 run_experiments.py ..."
        )
        print("(On Windows use --scenario baseline, or --no-netem with Clumsy.)")
        return 2
    if args.netem:
        netem_off(args.dev)  # remove leftovers from an old run

    outroot = os.path.join(
        HERE, "results", time.strftime("%Y%m%d_%H%M%S") + "_experiments"
    )
    os.makedirs(outroot, exist_ok=True)
    netem_log = open(os.path.join(outroot, "netem_commands.txt"), "w")

    fields = [
        "scenario",
        "run",
        "seed",
        "netem",
        "result",
        "commands",
        "complete_commands",
        "divergence_median_ms",
        "divergence_max_ms",
        "reported_divergence_median_ms",
        "max_abs_error_ms",
        "mean_error_ms",
        "deadline_miss_count",
        "late_injected",
        "late_dropped",
        "duplicate_exec",
        "offset_error_max_ms",
        "rtt_variance_ms2_mean",
        "exec_retransmissions",
        "no_reply",
        "rundir",
    ]
    runs_file = open(os.path.join(outroot, "runs.csv"), "w", newline="")
    runs_csv = csv.writer(runs_file)
    runs_csv.writerow(fields)

    all_rows = []
    try:
        for sc in scenarios:
            for k in range(1, args.repeats + 1):
                seed = args.seed + k - 1
                print(
                    "[runner] %s run %d/%d (seed %d, netem: %s)"
                    % (sc, k, args.repeats, seed, SCENARIOS[sc]["netem"] or "none"),
                    flush=True,
                )
                rundir, m = one_run(args, sc, k, seed, outroot, netem_log)
                row = {
                    "scenario": sc,
                    "run": k,
                    "seed": seed,
                    "netem": SCENARIOS[sc]["netem"] or "none",
                    "rundir": os.path.basename(rundir),
                }
                row.update(m)
                runs_csv.writerow(
                    [fmt(row[f]) if row[f] is not None else "" for f in fields]
                )
                runs_file.flush()
                all_rows.append(row)
                print(
                    "   -> %s  divergence median=%s max=%s ms  max|err|=%s ms  "
                    "misses=%s  late %s/%s dropped"
                    % (
                        m["result"],
                        fmt(m["divergence_median_ms"]),
                        fmt(m["divergence_max_ms"]),
                        fmt(m["max_abs_error_ms"]),
                        m["deadline_miss_count"],
                        m["late_dropped"],
                        m["late_injected"],
                    ),
                    flush=True,
                )
    finally:
        if args.netem:
            netem_off(args.dev)
        netem_log.close()
        runs_file.close()

    # min / median / max of each metric per scenario
    metrics = [
        "divergence_median_ms",
        "divergence_max_ms",
        "max_abs_error_ms",
        "deadline_miss_count",
        "offset_error_max_ms",
        "rtt_variance_ms2_mean",
    ]
    overall = True
    with open(os.path.join(outroot, "summary.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["scenario", "runs", "passed", "metric", "min", "median", "max"])
        print("\n=== Summary (%s) ===" % outroot)
        for sc in scenarios:
            rows = [r for r in all_rows if r["scenario"] == sc]
            passed = sum(1 for r in rows if r["result"] == "PASS")
            if passed != len(rows):
                overall = False
            print("%-10s %d/%d runs PASS" % (sc, passed, len(rows)))
            for name in metrics:
                values = [r[name] for r in rows if r[name] is not None]
                if values:
                    w.writerow(
                        [
                            sc,
                            len(rows),
                            passed,
                            name,
                            fmt(min(values)),
                            fmt(statistics.median(values)),
                            fmt(max(values)),
                        ]
                    )
                    print(
                        "    %-24s min=%-9s median=%-9s max=%s"
                        % (
                            name,
                            fmt(min(values)),
                            fmt(statistics.median(values)),
                            fmt(max(values)),
                        )
                    )

    print("\nOVERALL: %s" % ("PASS" if overall else "FAIL"))
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
