#!/usr/bin/env bash
# Runs the Phase 2 netem scenarios (needs root for tc / tcpdump).
# Examples:
#   ./run_experiments.sh                         # all 4 scenarios x 5 runs x 50 commands, with pcaps
#   ./run_experiments.sh --scenario jitter --repeats 2
cd "$(dirname "$0")" || exit 1
sudo python3 run_experiments.py --pcap "$@"