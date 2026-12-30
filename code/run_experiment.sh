#!/usr/bin/env bash
# Runs ONE test: 1 server + 4 clients, one scenario, one seed.
# Usage: ./run_experiment.sh [baseline|delay50|jitter|burstloss] [seed] [more run_experiments.py options]
# Examples:
#   ./run_experiment.sh                          # baseline, seed 1, no root needed
#   ./run_experiment.sh jitter 3                 # netem + pcap, asks for the sudo password
#   ./run_experiment.sh baseline 1 --commands 10 # shorter run
# Output: results/<date_time>_experiments/<scenario>_run1_seed<seed>/
cd "$(dirname "$0")" || exit 1
SCENARIO="${1:-baseline}"
SEED="${2:-1}"
shift; shift

if [ "$SCENARIO" = "baseline" ]; then
  python3 run_experiments.py --scenario baseline --repeats 1 --seed "$SEED" "$@"
else
  sudo python3 run_experiments.py --scenario "$SCENARIO" --repeats 1 --seed "$SEED" --pcap "$@"
fi
