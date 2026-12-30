#!/usr/bin/env bash
# Apply or remove the CDDAP test impairments on an interface (default: lo).
# Usage: sudo ./netem.sh <baseline|delay50|jitter|burstloss|clear|show> [interface]
DEV="${2:-lo}"
case "$1" in
  baseline)  tc qdisc del dev "$DEV" root 2>/dev/null; echo "no impairment on $DEV" ;;
  delay50)   tc qdisc replace dev "$DEV" root netem delay 50ms ;;
  jitter)    tc qdisc replace dev "$DEV" root netem delay 40ms 20ms ;;
  burstloss) tc qdisc replace dev "$DEV" root netem loss 5% 10% ;;
  clear)     tc qdisc del dev "$DEV" root 2>/dev/null; echo "cleared $DEV" ;;
  show)      ;;
  *) echo "usage: sudo $0 <baseline|delay50|jitter|burstloss|clear|show> [interface]"; exit 1 ;;
esac
tc qdisc show dev "$DEV"