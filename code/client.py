# client.py
# CDDAP client: receives commands and executes them at the right moment.
#
# What it does:
#   1. INIT     -> register with the server (re-send if no answer).
#   2. SYNC     -> 8 quick SYNC_REQ to find the clock offset, then one SYNC
#                  every "interval" ms (the server tells us the interval).
#   3. READY    -> DATA "state=READY" so the server knows we are synced.
#   4. EXECUTE_AT -> ACK it, then execute at (target - offset) on our clock.
#                  If the packet arrives after the deadline, drop it (MISSED).
#   5. ACTION_CONFIRM -> tell the server when we executed (re-send until ACKed).
#   6. Stop on DATA "cmd=SHUTDOWN" or after 15 s without any packet.
#
# The client uses one socket and one main loop (no threads).

import argparse
import csv
import json
import os
import signal
import socket
import statistics
import struct
import sys
import time

from cddap import (
    BUFFER_SIZE,
    INIT,
    INIT_ACK,
    SYNC_REQ,
    SYNC_RESP,
    EXECUTE_AT,
    ACTION_CONFIRM,
    DATA,
    ACK,
    ERROR,
    ACTION_NONE,
    ACTION_BREACH,
    ACTION_NAMES,
    FLAG_RETRANSMIT,
    FLAG_MISSED,
    INIT_ACK_FORMAT,
    SYNC_REQ_FORMAT,
    SYNC_RESP_FORMAT,
    EXECUTE_AT_FORMAT,
    ACTION_CONFIRM_FORMAT,
    encode_packet,
    decode_packet,
    now_us,
    sleep_until,
    packet_info,
)

# ---------------------------------------------------------------- settings
parser = argparse.ArgumentParser(description="CDDAP client")
parser.add_argument("--server", default="127.0.0.1")
parser.add_argument("--port", type=int, default=9999)
parser.add_argument("--id", type=int, required=True, help="client id (1..65535)")
parser.add_argument("--outdir", default=".")
parser.add_argument(
    "--skew-ms",
    type=float,
    default=0.0,
    help="make our clock wrong on purpose by this many ms",
)
args = parser.parse_args()
if not 1 <= args.id <= 65535:
    parser.error("--id must be from 1 to 65535 (0 is the server)")

CLIENT_ID = args.id
SERVER_ADDR = (args.server, args.port)
SKEW_US = int(args.skew_ms * 1000)
TIMEOUT_S = 0.3  # retransmission timeout
MAX_RETRIES = 5
INITIAL_SYNCS = 8
WINDOW = 16  # keep the last 16 sync samples
BEST = 8  # average the 8 samples with the lowest RTT
IDLE_TIMEOUT_S = 15

# ---------------------------------------------------------------- state
seq = 0  # our sequence number
samples = []  # list of (rtt_us, offset_us) from SYNC
lower_bounds = []  # piggyback lower bounds of the offset
corrections = 0  # how many times the lower bound started to fix the offset
bound_active = False  # True while the lower bound is raising the estimate
is_ready = False  # True after the server ACKed our READY
finished = False  # True after finish() has run once
offset_history = []
last_rtt_us = 0
sync_interval_ms = 1000

seen_commands = set()  # to never execute a command twice
waiting_commands = {}  # cmd_seq -> info about a command we will execute
unacked_confirms = {}  # cmd_seq -> [packet, last_send_time, tries, action, flags, payload]

stats = {
    "executed": 0,
    "deadline_miss_count": 0,
    "unsynced_miss": 0,
    "duplicate_exec": 0,
    "sync_samples": 0,
    "sync_lost": 0,
    "retransmissions": 0,
    "confirm_unacked": 0,
}

# ---------------------------------------------------------------- socket + log files
os.makedirs(args.outdir, exist_ok=True)
base = os.path.join(args.outdir, "client_%d_" % CLIENT_ID)

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

packets_file = open(base + "packets.csv", "w", newline="")
packets_csv = csv.writer(packets_file)
packets_csv.writerow(
    [
        "local_time_us",
        "direction",
        "msg_type",
        "client_id",
        "seq",
        "size_bytes",
        "peer",
        "header_ts_us",
        "flags",
        "action",
        "note",
    ]
)

events_file = open(base + "events.csv", "w", newline="")
events_csv = csv.writer(events_file)
events_csv.writerow(
    [
        "cmd_seq",
        "action",
        "status",
        "target_server_us",
        "rx_local_us",
        "target_local_us",
        "exec_local_us",
        "exec_server_est_us",
        "true_exec_us",
        "offset_ms",
        "lateness_ms",
        "sched_error_ms",
        "retransmit_flag",
    ]
)

sync_file = open(base + "sync.csv", "w", newline="")
sync_csv = csv.writer(sync_file)
sync_csv.writerow(
    [
        "local_time_us",
        "seq",
        "rtt_ms",
        "raw_offset_ms",
        "filtered_offset_ms",
        "interval_hint_ms",
        "attempts",
    ]
)


def my_time():
    # our (possibly wrong) local clock
    return now_us(SKEW_US)


def next_seq():
    global seq
    seq += 1
    return seq - 1


def log_packet(direction, packet, note=""):
    name, cid, s, ts, flags, action = packet_info(packet)
    packets_csv.writerow(
        [
            my_time(),
            direction,
            name,
            cid,
            s,
            len(packet),
            "%s:%s" % SERVER_ADDR,
            ts,
            flags,
            action,
            note,
        ]
    )


def send(packet, note=""):
    sock.sendto(packet, SERVER_ADDR)
    log_packet("TX", packet, note)


def receive(timeout):
    # Wait for one packet. Returns (packet dict, receive time) or (None, None).
    sock.settimeout(max(timeout, 0.0001))
    try:
        data, addr = sock.recvfrom(BUFFER_SIZE)
    except (socket.timeout, ConnectionResetError):
        return None, None
    rx = my_time()
    log_packet("RX", data)
    try:
        p = decode_packet(data)
    except ValueError:
        return None, None  # malformed packet, ignore it
    # piggyback lower bound: one-way delay is never negative, so
    # offset >= server_timestamp - our_receive_time
    lower_bounds.append(p["timestamp"] - rx)
    del lower_bounds[:-WINDOW]
    check_correction()
    return p, rx


# ---------------------------------------------------------------- clock offset
def average_offset():
    # Average the offset of the samples with the lowest RTT (they are the most exact).
    best = sorted(samples)[: max(1, round(len(samples) * BEST / WINDOW))]
    return sum(o for r, o in best) / len(best)


def get_offset():
    # The offset estimate, raised to the piggyback lower bound if it is below it.
    # This only reads the state, so it can be called as often as we want.
    if not samples:
        return None
    offset = average_offset()
    if lower_bounds and offset < max(lower_bounds):
        offset = max(lower_bounds)  # the estimate is impossible, raise it
    return offset


def check_correction():
    # Called only when a new sync sample or a new lower bound arrives.
    # Counts one correction each time the lower bound starts raising the estimate.
    global corrections, bound_active
    if not samples or not lower_bounds:
        return
    raised = average_offset() < max(lower_bounds)
    if raised and not bound_active:
        corrections += 1
    bound_active = raised


def handle_sync_resp(p, t4, sync_seq, attempts):
    global last_rtt_us, sync_interval_ms
    t1, t2, interval = struct.unpack(SYNC_RESP_FORMAT, p["payload"])
    t3 = p["timestamp"]
    rtt = (t4 - t1) - (t3 - t2)
    if rtt < 0:
        return
    offset = ((t2 - t1) + (t3 - t4)) / 2

    samples.append((rtt, offset))
    del samples[:-WINDOW]
    check_correction()
    last_rtt_us = rtt
    sync_interval_ms = interval
    stats["sync_samples"] += 1

    estimate = get_offset()
    offset_history.append(estimate / 1000)
    sync_csv.writerow(
        [
            t4,
            sync_seq,
            "%.3f" % (rtt / 1000),
            "%.3f" % (offset / 1000),
            "%.3f" % (estimate / 1000),
            interval,
            attempts,
        ]
    )


def make_sync_packet(sync_seq, retransmit):
    flags = FLAG_RETRANSMIT if retransmit else 0
    payload = struct.pack(SYNC_REQ_FORMAT, min(last_rtt_us, 0xFFFFFFFF))
    return encode_packet(
        SYNC_REQ, CLIENT_ID, sync_seq, my_time(), flags=flags, payload=payload
    )


# ---------------------------------------------------------------- stop-and-wait
def send_and_wait(make_packet, reply_type, reply_seq, retries):
    # Send a packet and wait for the reply. Re-send on timeout.
    # make_packet(retransmit) builds the packet (a new timestamp every time).
    for attempt in range(retries + 1):
        if attempt > 0:
            stats["retransmissions"] += 1
        send(make_packet(attempt > 0), "retransmission" if attempt > 0 else "")
        end = time.monotonic() + TIMEOUT_S
        while time.monotonic() < end:
            p, rx = receive(end - time.monotonic())
            if p is None:
                continue
            if p["type"] == reply_type and p["seq"] == reply_seq:
                return p, rx, attempt + 1
            if p["type"] == ERROR:
                print(
                    "[client %d] ERROR from server, code %d"
                    % (CLIENT_ID, p["payload"][0])
                )
    return None, None, retries + 1


# ---------------------------------------------------------------- commands
def on_execute_at(p, rx):
    cmd = p["seq"]
    action = p["action"]
    retx = p["flags"] & FLAG_RETRANSMIT

    # always ACK, so the server stops re-sending
    send(encode_packet(ACK, CLIENT_ID, cmd, my_time()))

    if cmd in seen_commands:
        stats["duplicate_exec"] += 1
        events_csv.writerow(
            [
                cmd,
                ACTION_NAMES[action],
                "DUPLICATE_IGNORED",
                "",
                rx,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                retx,
            ]
        )
        return
    seen_commands.add(cmd)

    target_server = struct.unpack(EXECUTE_AT_FORMAT, p["payload"])[0]
    offset = get_offset()

    if offset is None:
        stats["unsynced_miss"] += 1
        events_csv.writerow(
            [
                cmd,
                ACTION_NAMES[action],
                "MISSED_UNSYNCED",
                target_server,
                rx,
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                retx,
            ]
        )
        send_confirm(cmd, action, 0, target_server, 0, missed=True)
        return

    target_local = int(target_server - offset)
    if rx >= target_local:
        # the deadline already passed -> drop the command
        late_ms = (rx - target_local) / 1000
        stats["deadline_miss_count"] += 1
        print(
            "[client %d] DEADLINE MISS cmd %d: arrived %.2f ms after target - dropped"
            % (CLIENT_ID, cmd, late_ms),
            flush=True,
        )
        events_csv.writerow(
            [
                cmd,
                ACTION_NAMES[action],
                "MISSED_LATE",
                target_server,
                rx,
                target_local,
                "",
                "",
                "",
                "%.3f" % (offset / 1000),
                "%.3f" % late_ms,
                "",
                retx,
            ]
        )
        send_confirm(cmd, action, 0, target_server, offset, missed=True)
        return

    # keep it and execute it later
    waiting_commands[cmd] = {
        "action": action,
        "target": target_server,
        "rx": rx,
        "retx": retx,
    }


def execute_command(cmd):
    c = waiting_commands.pop(cmd)
    offset = get_offset()  # newest offset estimate
    target_local = int(c["target"] - offset)
    exec_local = sleep_until(target_local, SKEW_US)
    true_exec = now_us()  # real clock, only for the test results

    # ---- the action happens here ----
    exec_server = int(exec_local + offset)  # our execution time in server clock
    stats["executed"] += 1
    events_csv.writerow(
        [
            cmd,
            ACTION_NAMES[c["action"]],
            "EXECUTED",
            c["target"],
            c["rx"],
            target_local,
            exec_local,
            exec_server,
            true_exec,
            "%.3f" % (offset / 1000),
            "",
            "%.3f" % ((exec_local - target_local) / 1000),
            c["retx"],
        ]
    )
    send_confirm(cmd, c["action"], exec_server, c["target"], offset, missed=False)


def send_confirm(cmd, action, exec_server, target_server, offset, missed):
    flags = FLAG_MISSED if missed else 0
    payload = struct.pack(
        ACTION_CONFIRM_FORMAT, exec_server, target_server, int(offset)
    )
    packet = encode_packet(
        ACTION_CONFIRM,
        CLIENT_ID,
        cmd,
        my_time(),
        action=action,
        flags=flags,
        payload=payload,
    )
    send(packet)
    unacked_confirms[cmd] = [packet, time.monotonic(), 1, action, flags, payload]


def resend_confirms():
    for cmd in list(unacked_confirms):
        packet, last, tries, action, flags, payload = unacked_confirms[cmd]
        if time.monotonic() - last < TIMEOUT_S:
            continue
        if tries > MAX_RETRIES:
            stats["confirm_unacked"] += 1
            del unacked_confirms[cmd]
            continue
        packet = encode_packet(
            ACTION_CONFIRM,
            CLIENT_ID,
            cmd,
            my_time(),
            action=action,
            flags=flags | FLAG_RETRANSMIT,
            payload=payload,
        )
        send(packet, "retransmission")
        stats["retransmissions"] += 1
        unacked_confirms[cmd] = [
            packet,
            time.monotonic(),
            tries + 1,
            action,
            flags,
            payload,
        ]


# ---------------------------------------------------------------- main
def run_client():
    global is_ready
    # 1. INIT
    init_seq = next_seq()
    make_init = lambda retx: encode_packet(
        INIT,
        CLIENT_ID,
        init_seq,
        my_time(),
        flags=FLAG_RETRANSMIT if retx else 0,
        payload=b"CDDAP-client",
    )
    p, rx, n = send_and_wait(make_init, INIT_ACK, init_seq, MAX_RETRIES)
    if p is None:
        print("[client %d] INIT FAILED" % CLIENT_ID)
        return
    session = struct.unpack(INIT_ACK_FORMAT, p["payload"])[0]
    print("[client %d] INIT OK (session=%d)" % (CLIENT_ID, session), flush=True)

    # 2. first quick syncs (30 ms apart)
    for i in range(INITIAL_SYNCS):
        s = next_seq()
        p, t4, n = send_and_wait(
            lambda retx: make_sync_packet(s, retx), SYNC_RESP, s, 2
        )
        if p is None:
            stats["sync_lost"] += 1
        else:
            handle_sync_resp(p, t4, s, n)
        time.sleep(0.03)

    if len(samples) < 3:
        print("[client %d] could not synchronize - giving up" % CLIENT_ID)
        return

    # 3. READY
    ready_seq = next_seq()
    text = "state=READY;offset_ms=%.3f" % (get_offset() / 1000)
    make_ready = lambda retx: encode_packet(
        DATA,
        CLIENT_ID,
        ready_seq,
        my_time(),
        flags=FLAG_RETRANSMIT if retx else 0,
        payload=text.encode(),
    )
    p, rx, n = send_and_wait(make_ready, ACK, ready_seq, MAX_RETRIES)
    is_ready = p is not None
    print(
        "[client %d] READY=%s offset=%.3f ms"
        % (CLIENT_ID, is_ready, get_offset() / 1000),
        flush=True,
    )

    # 4. main loop
    sync_seq = None  # the SYNC_REQ we are waiting for (None = none)
    sync_sent = 0
    sync_tries = 0
    next_sync = time.monotonic() + sync_interval_ms / 1000
    last_rx = time.monotonic()

    while True:
        # a) execute a waiting command if its time is less than 50 ms away
        for cmd in sorted(waiting_commands):
            local_target = waiting_commands[cmd]["target"] - get_offset()
            if local_target - my_time() < 50000:
                execute_command(cmd)

        # is a command coming soon? then do not start a new SYNC (it would be measured
        # badly while we are busy executing)
        busy_soon = False
        for cmd in waiting_commands:
            if waiting_commands[cmd]["target"] - get_offset() - my_time() < 150000:
                busy_soon = True

        # b) time for a new SYNC?
        if sync_seq is None and time.monotonic() >= next_sync and not busy_soon:
            sync_seq = next_seq()
            send(make_sync_packet(sync_seq, False))
            sync_sent = time.monotonic()
            sync_tries = 1

        # c) no SYNC_RESP? re-send it (2 times), then give up on this one
        rtt_ms = last_rtt_us / 1000
        sync_timeout = max(TIMEOUT_S, 3 * rtt_ms / 1000)
        if sync_seq is not None and time.monotonic() - sync_sent > sync_timeout:
            if sync_tries <= 2:
                send(make_sync_packet(sync_seq, True), "retransmission")
                stats["retransmissions"] += 1
                sync_sent = time.monotonic()
                sync_tries += 1
            else:
                stats["sync_lost"] += 1
                sync_seq = None
                next_sync = time.monotonic() + sync_interval_ms / 1000

        # d) re-send ACTION_CONFIRMs that were not ACKed
        resend_confirms()

        # e) stop if the server is silent for too long
        if time.monotonic() - last_rx > IDLE_TIMEOUT_S:
            print(
                "[client %d] server silent for %d s - stopping"
                % (CLIENT_ID, IDLE_TIMEOUT_S)
            )
            break

        # f) receive one packet (wait at most 5 ms)
        p, rx = receive(0.005)
        if p is None:
            continue
        last_rx = time.monotonic()
        msg = p["type"]

        if msg == SYNC_RESP and p["seq"] == sync_seq:
            handle_sync_resp(p, rx, sync_seq, sync_tries)
            sync_seq = None
            next_sync = time.monotonic() + sync_interval_ms / 1000
        elif msg == EXECUTE_AT and p["action"] == ACTION_BREACH:
            on_execute_at(p, rx)  # other actions (ABORT) are reserved, ignore them
        elif msg == ACK and p["action"] != ACTION_NONE:
            unacked_confirms.pop(p["seq"], None)  # confirm ACKed
        elif msg == DATA and b"cmd=SHUTDOWN" in p["payload"]:
            print("[client %d] SHUTDOWN received" % CLIENT_ID, flush=True)
            break
        elif msg == ERROR:
            print(
                "[client %d] ERROR from server, code %d" % (CLIENT_ID, p["payload"][0])
            )


def finish(ok):
    # Write the summary and close the socket and the files (runs only once).
    global finished
    if finished:
        return 0 if ok else 1
    finished = True
    rtts = [r / 1000 for r, o in samples]
    offset = get_offset()
    summary = dict(stats)
    summary["client_id"] = CLIENT_ID
    summary["ok"] = ok
    summary["skew_ms"] = args.skew_ms
    summary["expected_offset_ms"] = -args.skew_ms
    summary["calculated_clock_offset_ms"] = (
        offset / 1000 if offset is not None else None
    )
    summary["offset_error_ms"] = (
        offset / 1000 + args.skew_ms if offset is not None else None
    )
    summary["offset_min_ms"] = min(offset_history) if offset_history else None
    summary["offset_max_ms"] = max(offset_history) if offset_history else None
    summary["rtt_mean_ms"] = statistics.mean(rtts) if rtts else None
    summary["rtt_variance_ms2"] = statistics.pvariance(rtts) if rtts else None
    summary["rtt_stdev_ms"] = statistics.pstdev(rtts) if rtts else None
    summary["piggyback_corrections"] = corrections
    summary["last_interval_hint_ms"] = sync_interval_ms

    with open(base + "summary.json", "w") as f:
        json.dump(summary, f, indent=2)

    print(
        "[client %d] done: executed=%d deadline_miss=%d dup=%d offset=%s ms (expected %.1f)"
        % (
            CLIENT_ID,
            stats["executed"],
            stats["deadline_miss_count"],
            stats["duplicate_exec"],
            (
                "%.3f" % summary["calculated_clock_offset_ms"]
                if offset is not None
                else "n/a"
            ),
            -args.skew_ms,
        ),
        flush=True,
    )

    sock.close()
    packets_file.close()
    events_file.close()
    sync_file.close()
    return 0 if ok else 1


def stop_on_sigterm(signum, frame):
    # turn "kill" / SIGTERM into the same thing as Ctrl+C
    raise KeyboardInterrupt


def main():
    try:
        signal.signal(signal.SIGTERM, stop_on_sigterm)
    except (ValueError, OSError, AttributeError):
        pass  # not supported here, Ctrl+C still works

    code = 1
    try:
        run_client()
    except KeyboardInterrupt:
        print("[client %d] interrupted - saving logs" % CLIENT_ID, flush=True)
    finally:
        code = finish(is_ready)
    return code


if __name__ == "__main__":
    sys.exit(main())
