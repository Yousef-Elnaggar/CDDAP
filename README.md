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
| `README.txt` | This file, with the demo video link above |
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
