# CDDAP - Coordinated Deadline-Driven Action Protocol (v1)

**Computer Networks Major Task, Fall 2026 - Project 3 (Synchronized Tactical Breach)**  
**Phase 3**

## Team

1. Youssef Atef Ibrahim Abd-Elkadder Elnaggar — `23P0341`
2. Shrouk Gamil Aboud — `2201086`
3. Kirollos Elkess Antonious Louiz Hanna — `2300411`
4. Zeyad Magdy Mostafa Ibrahem — `18P4163`
5. Mohamed Ashraf Salah Metwally Abdallah — `23P0185`

- **Phase 1 Demo Video Link:** https://drive.google.com/file/d/1O3OCztwyosm-8Fr5WYTkVBKjniAx-6PZ/view?usp=sharing
- **Phase 3 Demo Video Link:** https://engasuedu-my.sharepoint.com/:v:/r/personal/23p0185_eng_asu_edu_eg/_layouts/15/stream.aspx?id=%2Fpersonal%2F23p0185_eng_asu_edu_eg%2FDocuments%2FCDDAP%20Project%20%28CSE361%29%2FCDDAP_Phase3_Demo_Video.mp4&share=cQolEU4tW8EoTadQXsrCBuJ8EgUDYHS3bTNcGZNnsqTapa_9tw

---

## 0. This Submission Folder

| Item | Description |
|---|---|
| `README.md` | This file, with the demo video link above |
| `code/docs/CDDAP_Mini_RFC_Final.pdf` | Final Mini-RFC (8 pages) |
| `code/docs/CDDAP_Technical_Report.pdf` | Technical report (7 pages) |
| `code/docs/CDDAP_Slides.pptx` | Presentation slides (10) |
| `code/` | Full code, scripts, documents and raw results |

All paths and commands in the sections below are relative to `code/`.

---

## 1. Requirements

- Python 3.8+. The protocol and the test runner use only the standard library. `make_plots.py` also needs `matplotlib`.
- Protocol code (`cddap.py`, `server.py`, `client.py`) runs on Linux and Windows (use `python` instead of `python3` on Windows).
- The `netem` test scenarios need Linux (tested on WSL2 Ubuntu) with:
  - `tc` (package `iproute2`) and `tcpdump`, run with `sudo`.
- Environment of the submitted results: Windows 11 with WSL2 Ubuntu 26.04, Python 3.14.3, `iproute2` 6.19.0, `tcpdump` 4.99.6. The figures were rebuilt with `matplotlib` 3.11.2 and gave the same numbers.

---

## 2. Files

- `code/cddap.py` — Shared protocol file: constants (header format, message types, flags, error codes, payload formats), `encode_packet()`, `decode_packet()` and two small time helpers
- `code/server.py` — Server (time authority + breach coordinator). One socket, one loop, no threads: `receive_for()` answers `INIT` / `SYNC` / `DATA` / `ACK` / `ACTION_CONFIRM`, `run_command()` sends `EXECUTE_AT` (re-sent only until the deadline) and computes the divergence
- `code/client.py` — Client (executor). One socket, one main loop, no threads: `INIT`, 8 quick `SYNC`s, `READY`, then background `SYNC`, deadline buffering, late-packet drop and `ACTION_CONFIRM`
- `code/run_experiments.py` — Automated test runner: 4 netem scenarios x 5 runs x 50 commands, pcap capture, metrics, pass/fail, min/median/max summary
- `code/run_experiments.sh` — Linux wrapper: `sudo python3 run_experiments.py --pcap`
- `code/run_experiment.sh` — One single test: `./run_experiment.sh <scenario> <seed>`
- `code/make_plots.py` — Rebuilds the figures and numbers of the technical report from the CSV / JSON logs (the only file that needs `matplotlib`)
- `code/netem.sh` — Apply / remove each netem profile by hand
- `code/docs/proposal.md` — Project proposal (Phase 1)
- `code/docs/CDDAP_Mini_RFC_Final.pdf` — Final Mini-RFC (Phase 3)
- `code/docs/mini_rfc_final.md` — Source of the final Mini-RFC
- `code/docs/CDDAP_Technical_Report.pdf` — Technical report (Phase 3)
- `code/docs/CDDAP_Slides.pptx` — Presentation slides (Phase 3)
- `code/docs/plots/` — Report figures and `report_numbers.txt` (made by `make_plots.py`)
- `code/docs/figures/` — Mini-RFC figures: message sequence and client FSM (SVG)
- `code/docs/mini_rfc_draft.md` — Mini-RFC draft as submitted in Phase 2 (kept for history)
- `CDDAP_README.pdf` — This file as a PDF
- `code/results/` — Created automatically; one folder per experiment session

---

## 3. Quick Test (about 20 seconds)

- **Linux / WSL2:** `sudo python3 run_experiments.py --scenario baseline --repeats 1 --commands 10`
- **Windows:** `python run_experiments.py --scenario baseline --repeats 1 --commands 10`

Expected last line: `"OVERALL: PASS"`.

---

## 4. Run All Test Scenarios (Linux / WSL2, about 15-20 minutes)

If the `.sh` files were edited on Windows, fix line endings once:

```bash
sed -i 's/\r$//' *.sh && chmod +x *.sh
```

Run everything (4 scenarios x 5 runs x 50 commands, pcap for runs 1-2):

```bash
sudo python3 run_experiments.py --pcap        # or: ./run_experiments.sh
```

One scenario only:

```bash
sudo python3 run_experiments.py --scenario jitter --repeats 2 --pcap
# scenarios: baseline, delay50, jitter, burstloss
```

Options: `--repeats 5  --commands 50  --seed 1  --port 9999  --dev lo  --late-test-ratio 0.1  --pcap  --no-netem`

Each run starts 1 server + 4 clients on `127.0.0.1`. Clients have simulated clock errors of 0, +150, -90 and +400 ms. Run `k` uses seed `(1 + k - 1)`, so runs are reproducible.

---

## 5. Netem Commands (applied to the loopback interface `"lo"`)

| Scenario | Command | Pass criterion |
|---|---|---|
| Baseline | (none) | divergence <= 5 ms |
| Symmetric delay | `sudo tc qdisc add dev lo root netem delay 50ms` | `\|exec - target\| <= 15 ms` |
| High jitter | `sudo tc qdisc add dev lo root netem delay 40ms 20ms` | `\|exec - target\| <= 25 ms` |
| Bursty loss | `sudo tc qdisc add dev lo root netem loss 5% 10%` | all late packets dropped |
| Remove | `sudo tc qdisc del dev lo root` | |

In every scenario, each client must also execute every command. The only exception is a late command in the bursty loss scenario, which the client must drop.

`run_experiments.py` applies and removes these automatically. By hand:

```bash
sudo ./netem.sh delay50
sudo ./netem.sh show
sudo ./netem.sh clear
```

Bursty loss late-packet test: for about 10% of commands the server sends one client's `EXECUTE_AT` 20 ms AFTER the deadline (marked `"LATE-TEST"` in `server_packets.csv`) to check that the client detects and drops late packets.

Windows without WSL: run the clients/server normally and add impairment with Clumsy ([https://jagt.github.io/clumsy/](https://jagt.github.io/clumsy/)), then use: `python run_experiments.py --no-netem ...`

---

## 6. Output Files

```text
results/<date_time>_experiments/
    summary.csv            min / median / max of each metric per scenario
    runs.csv               one row of metrics per run (PASS/FAIL)
    netem_commands.txt     exact tc commands used
    <scenario>_run<k>_seed<s>/
        <scenario>_run<k>.pcap     packet capture (runs 1 and 2; open in Wireshark,
                                   filter: udp.port == 9999)
        server_packets.csv         every packet sent/received by the server
        commands.csv               per command: lead, target, executed/missed,
                                   execution_divergence_ms
        confirms.csv               per command and client: status, execution error
        server_summary.json
        client_<id>_packets.csv    every packet sent/received by the client
        client_<id>_events.csv     per command: EXECUTED / MISSED_LATE / DUPLICATE_IGNORED,
                                   target, execution time, lateness
        client_<id>_sync.csv       calculated_clock_offset and RTT over time
        client_<id>_summary.json   deadline_miss_count, rtt_variance, final offset
```

Submitted results: `results/20261219_000911_experiments` (all 20 runs PASS)

---

## 7. Run Manually (5 terminals)

Terminal 1 (server):

```bash
python3 server.py --host 0.0.0.0 --port 9999 --clients 4 --commands 50 --outdir out
```

Terminals 2-5 (clients, different `--id`):

```bash
python3 client.py --server 127.0.0.1 --port 9999 --id 1 --outdir out
python3 client.py --server 127.0.0.1 --port 9999 --id 2 --outdir out --skew-ms 150
... (ids 3 and 4)
```

The server starts sending commands once 4 clients are `READY` and stops them with `SHUTDOWN` at the end. `Ctrl+C` (or `kill` / `SIGTERM`) stops the server or a client cleanly: the CSV logs and the summary JSON are still saved. To use several machines, run the server on one and pass its IP with `--server` on the others.

---

## 8. What Phase 2 Adds

- `EXECUTE_AT` with an absolute target (lead 300-1000 ms) sent to all `READY` clients
- Deadline buffering: client executes at `(target - offset)` with sleep + busy-wait
- Late packet handling: `EXECUTE_AT` arriving after the deadline is dropped and logged
- `ACTION_CONFIRM` with execution time; server computes execution divergence
- Continuous clock sync with a rolling, RTT-filtered offset (16 samples, best 8)
- Adaptive sync interval hint from RTT jitter (original mechanism)
- Piggyback timestamp lower bound on the offset (original mechanism)
- Error handling: duplicates, retransmissions, unsynced clients, missing confirms, malformed packets, shutdown

After Phase 2 (the results in section 6 were recorded before these checks were added):

- `decode_packet()` also checks the action and the payload size of each message type, so the client ignores such a malformed packet instead of stopping
- The client ignores `EXECUTE_AT` with the reserved `ABORT` action
- `run_experiments.py` fails a run if a client did not execute (or drop) every command

---

## 9. Reproducing the Results

- One test, 50 commands: `./run_experiment.sh baseline 1`
- One netem test (Linux): `./run_experiment.sh jitter 3`
- The full set of 20 runs: `./run_experiments.sh`

Figures and numbers of the technical report:

```bash
pip install matplotlib
python make_plots.py results/20261219_000911_experiments --out docs/plots
```

Seeds are fixed (run `k` uses seed `k`), so the lead times and the late-packet tests repeat. The measured times still change a little between runs, because they depend on the operating system scheduler and on the random delay/loss of netem.

The one session included in `results/`:

- `results/20261219_000911_experiments` — Phase 2 submission (use this one)
