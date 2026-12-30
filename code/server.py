# server.py
# CDDAP server: the time authority and the coordinator.
#
# What it does:
#   1. Waits until 4 clients have sent INIT and are READY.
#   2. Answers SYNC_REQ so the clients can find their clock offset.
#   3. Sends EXECUTE_AT commands (target = now + 300..1000 ms) to all clients.
#      A command is re-sent to clients that did not ACK it, but only until
#      the deadline (a late command is useless).
#   4. Collects ACTION_CONFIRM packets and computes the execution divergence.
#   5. Sends SHUTDOWN at the end.
#
# The server uses one socket and one loop (no threads). The function
# receive_for(seconds) reads and answers packets for that many seconds.

import argparse
import csv
import json
import os
import random
import signal
import socket
import statistics
import struct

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
    ACTION_BREACH,
    FLAG_RETRANSMIT,
    FLAG_MISSED,
    ERR_MALFORMED,
    ERR_NOT_INITIALIZED,
    ERR_UNSUPPORTED,
    INIT_ACK_FORMAT,
    SYNC_REQ_FORMAT,
    SYNC_RESP_FORMAT,
    EXECUTE_AT_FORMAT,
    ACTION_CONFIRM_FORMAT,
    encode_packet,
    decode_packet,
    now_us,
    packet_info,
)

# ---------------------------------------------------------------- settings
parser = argparse.ArgumentParser(description="CDDAP server")
parser.add_argument("--host", default="0.0.0.0")
parser.add_argument("--port", type=int, default=9999)
parser.add_argument("--clients", type=int, default=4)
parser.add_argument("--commands", type=int, default=50)
parser.add_argument("--outdir", default=".")
parser.add_argument("--seed", type=int, default=1)
parser.add_argument(
    "--late-test-ratio",
    type=float,
    default=0.0,
    help="part of the commands where one client gets its copy late",
)
args = parser.parse_args()

SERVER_ID = 0
LEAD_MIN_MS = 300
LEAD_MAX_MS = 1000
GAP_MS = 200  # pause between two commands
CONFIRM_TIMEOUT_MS = 1500  # wait this long after the deadline for confirms
WARMUP_S = 2  # wait after all clients are READY
LATE_BY_MS = 20  # the late-test copy is sent 20 ms after the deadline

random.seed(args.seed)

# ---------------------------------------------------------------- state
# clients[client_id] = {"addr", "session", "ready", "rtts", "seen_data", "offset_ms"}
clients = {}
# commands[cmd_seq] = {"target", "acked": set(), "confirms": {client_id: {...}}}
commands = {}
stats = {
    "rx": 0,
    "tx": 0,
    "bad": 0,
    "dup_data": 0,
    "dup_confirm": 0,
    "exec_retx": 0,
    "late_injected": 0,
}
results = []  # one entry per command, used for the summary

# ---------------------------------------------------------------- socket + log files
os.makedirs(args.outdir, exist_ok=True)

sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.bind((args.host, args.port))

packets_file = open(os.path.join(args.outdir, "server_packets.csv"), "w", newline="")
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

commands_file = open(os.path.join(args.outdir, "commands.csv"), "w", newline="")
commands_csv = csv.writer(commands_file)
commands_csv.writerow(
    [
        "cmd_seq",
        "action",
        "lead_ms",
        "target_us",
        "clients",
        "executed",
        "missed",
        "no_reply",
        "divergence_ms",
        "max_abs_error_ms",
        "mean_error_ms",
        "exec_retransmissions",
        "late_injected_client",
    ]
)

confirms_file = open(os.path.join(args.outdir, "confirms.csv"), "w", newline="")
confirms_csv = csv.writer(confirms_file)
confirms_csv.writerow(
    [
        "cmd_seq",
        "client_id",
        "status",
        "target_us",
        "exec_server_us",
        "error_ms",
        "client_offset_ms",
        "confirm_rx_us",
        "duplicate_confirms",
    ]
)


def log_packet(direction, packet, addr, time_us, note=""):
    name, cid, seq, ts, flags, action = packet_info(packet)
    packets_csv.writerow(
        [
            time_us,
            direction,
            name,
            cid,
            seq,
            len(packet),
            "%s:%s" % addr,
            ts,
            flags,
            action,
            note,
        ]
    )


def send(packet, addr, note=""):
    sock.sendto(packet, addr)
    log_packet("TX", packet, addr, now_us(), note)
    stats["tx"] += 1


def send_error(addr, seq, code):
    send(
        encode_packet(ERROR, SERVER_ID, seq, now_us(), payload=bytes([code])),
        addr,
        "error code %d" % code,
    )


# ---------------------------------------------------------------- receiving
def receive_for(seconds):
    # Read and handle every packet that arrives during the next `seconds`.
    end = now_us() + int(seconds * 1000000)
    while True:
        left = (end - now_us()) / 1000000
        if left <= 0:
            return
        sock.settimeout(left)
        try:
            packet, addr = sock.recvfrom(BUFFER_SIZE)
        except socket.timeout:
            return
        except ConnectionResetError:  # Windows can raise this for UDP, ignore it
            continue
        t2 = now_us()  # receive time (t2 in the sync formula)
        stats["rx"] += 1
        log_packet("RX", packet, addr, t2)

        try:
            p = decode_packet(packet)
        except ValueError as e:
            stats["bad"] += 1
            print("[server] bad packet from", addr, ":", e)
            send_error(addr, 0, ERR_MALFORMED)
            continue

        try:
            handle_packet(p, addr, t2)
        except (struct.error, ValueError) as e:
            stats["bad"] += 1
            print("[server] bad payload from", addr, ":", e)
            send_error(addr, p["seq"], ERR_MALFORMED)


def handle_packet(p, addr, t2):
    cid = p["client_id"]
    seq = p["seq"]
    msg = p["type"]

    # ---- INIT: register the client (a repeated INIT gets the same session id)
    if msg == INIT:
        if cid not in clients:
            clients[cid] = {
                "addr": addr,
                "session": len(clients) + 1,
                "ready": False,
                "rtts": [],
                "seen_data": set(),
                "offset_ms": None,
            }
            print("[server] client %d registered from %s" % (cid, addr))
        clients[cid]["addr"] = addr
        payload = struct.pack(INIT_ACK_FORMAT, clients[cid]["session"])
        send(encode_packet(INIT_ACK, SERVER_ID, seq, now_us(), payload=payload), addr)
        return

    # every other message needs a registered client
    if cid not in clients:
        send_error(addr, seq, ERR_NOT_INITIALIZED)
        return
    client = clients[cid]
    client["addr"] = addr

    # ---- SYNC_REQ: answer with t1, t2 and the next sync interval
    if msg == SYNC_REQ:
        last_rtt_us = struct.unpack(SYNC_REQ_FORMAT, p["payload"])[0]
        if last_rtt_us > 0:
            client["rtts"].append(last_rtt_us / 1000)
            client["rtts"] = client["rtts"][-16:]  # keep the last 16
        interval = sync_interval_ms(client["rtts"])
        t1 = p["timestamp"]
        t3 = now_us()
        payload = struct.pack(SYNC_RESP_FORMAT, t1, t2, interval)
        send(
            encode_packet(SYNC_RESP, SERVER_ID, seq, t3, payload=payload),
            addr,
            "hint=%dms" % interval,
        )

    # ---- DATA: the client says it is READY
    elif msg == DATA:
        text = p["payload"].decode("ascii", "ignore")
        note = ""
        if seq in client["seen_data"]:
            stats["dup_data"] += 1
            note = "duplicate (re-ACKed)"
        client["seen_data"].add(seq)
        if "state=READY" in text and not client["ready"]:
            client["ready"] = True
            client["offset_ms"] = text.split("offset_ms=")[-1]
            print(
                "[server] client %d READY (offset %s ms)" % (cid, client["offset_ms"])
            )
        send(encode_packet(ACK, SERVER_ID, seq, now_us()), addr, note)

    # ---- ACK: the client received an EXECUTE_AT
    elif msg == ACK:
        if seq in commands:
            commands[seq]["acked"].add(cid)

    # ---- ACTION_CONFIRM: the client executed (or missed) a command
    elif msg == ACTION_CONFIRM:
        exec_time, target_echo, offset_us = struct.unpack(
            ACTION_CONFIRM_FORMAT, p["payload"]
        )
        note = ""
        if seq not in commands:
            note = "confirm for unknown command"
        else:
            cmd = commands[seq]
            cmd["acked"].add(cid)
            if cid in cmd["confirms"]:
                cmd["confirms"][cid]["dups"] += 1
                stats["dup_confirm"] += 1
                note = "duplicate confirm (re-ACKed)"
            else:
                missed = p["flags"] & FLAG_MISSED
                cmd["confirms"][cid] = {
                    "status": "MISSED" if missed else "EXECUTED",
                    "exec": None if missed else exec_time,
                    "offset_ms": offset_us / 1000,
                    "rx": t2,
                    "dups": 0,
                }
        # the ACK echoes the action, so the client knows it is a confirm ACK
        send(
            encode_packet(ACK, SERVER_ID, seq, now_us(), action=p["action"]), addr, note
        )

    else:
        send_error(addr, seq, ERR_UNSUPPORTED)


# ---------------------------------------------------------------- formulas
def sync_interval_ms(rtts):
    # Adaptive sync interval: more jitter -> sync more often.
    # interval = 1000 / (1 + stdev / 5 ms), between 200 and 1000 ms
    if len(rtts) < 2:
        return 1000
    jitter = statistics.pstdev(rtts)
    interval = 1000 / (1 + jitter / 5)
    return int(max(200, min(1000, interval)))


def retransmit_timeout_us(cid):
    # RTO = mean(RTT) + 4 * stdev(RTT), at least 50 ms (100 ms with < 2 samples)
    rtts = clients[cid]["rtts"]
    if len(rtts) < 2:
        return 100000
    rto_ms = statistics.mean(rtts) + 4 * statistics.pstdev(rtts)
    return int(max(50, rto_ms) * 1000)


# ---------------------------------------------------------------- one command
def send_command(cmd_seq, cid, retransmit=False, note=""):
    flags = FLAG_RETRANSMIT if retransmit else 0
    payload = struct.pack(EXECUTE_AT_FORMAT, commands[cmd_seq]["target"])
    packet = encode_packet(
        EXECUTE_AT,
        SERVER_ID,
        cmd_seq,
        now_us(),
        action=ACTION_BREACH,
        flags=flags,
        payload=payload,
    )
    send(packet, clients[cid]["addr"], note)


def run_command(cmd_seq, ready):
    lead_ms = random.uniform(LEAD_MIN_MS, LEAD_MAX_MS)

    # late-packet test: sometimes one client gets its copy after the deadline
    late_client = None
    if args.late_test_ratio > 0 and random.random() < args.late_test_ratio:
        late_client = random.choice(ready)

    target = now_us() + int(lead_ms * 1000)
    commands[cmd_seq] = {"target": target, "acked": set(), "confirms": {}}

    # 1. send to every client (not the late-test client yet)
    last_sent = {}
    for cid in ready:
        if cid != late_client:
            send_command(cmd_seq, cid, note="lead=%.1fms" % lead_ms)
            last_sent[cid] = now_us()

    # 2. re-send to clients that did not ACK, but stop 5 ms before the deadline
    retx = 0
    while now_us() < target - 5000:
        receive_for(0.005)
        for cid in last_sent:
            not_acked = cid not in commands[cmd_seq]["acked"]
            waited = now_us() - last_sent[cid]
            if not_acked and waited >= retransmit_timeout_us(cid):
                send_command(cmd_seq, cid, retransmit=True, note="retransmission")
                last_sent[cid] = now_us()
                retx += 1
    receive_for((target - now_us()) / 1000000)  # wait for the deadline

    # 3. late-packet test: send this client's copy after the deadline
    if late_client is not None:
        receive_for(LATE_BY_MS / 1000)
        send_command(
            cmd_seq,
            late_client,
            note="LATE-TEST copy sent %d ms after deadline" % LATE_BY_MS,
        )
        stats["late_injected"] += 1

    # 4. wait for the confirms (or until the timeout)
    end = now_us() + CONFIRM_TIMEOUT_MS * 1000
    while now_us() < end and len(commands[cmd_seq]["confirms"]) < len(ready):
        receive_for(0.01)

    save_command_result(cmd_seq, ready, lead_ms, target, retx, late_client)


def save_command_result(cmd_seq, ready, lead_ms, target, retx, late_client):
    confirms = commands[cmd_seq]["confirms"]
    exec_times = []
    missed = 0
    no_reply = 0

    for cid in ready:
        c = confirms.get(cid)
        if c is None:
            no_reply += 1
            confirms_csv.writerow([cmd_seq, cid, "NO_REPLY", target, "", "", "", "", 0])
        elif c["status"] == "MISSED":
            missed += 1
            confirms_csv.writerow(
                [
                    cmd_seq,
                    cid,
                    "MISSED",
                    target,
                    "",
                    "",
                    "%.3f" % c["offset_ms"],
                    c["rx"],
                    c["dups"],
                ]
            )
        else:
            exec_times.append(c["exec"])
            error_ms = (c["exec"] - target) / 1000
            confirms_csv.writerow(
                [
                    cmd_seq,
                    cid,
                    "EXECUTED",
                    target,
                    c["exec"],
                    "%.3f" % error_ms,
                    "%.3f" % c["offset_ms"],
                    c["rx"],
                    c["dups"],
                ]
            )

    divergence = max_error = mean_error = ""
    if exec_times:
        errors = [(t - target) / 1000 for t in exec_times]
        divergence = "%.3f" % ((max(exec_times) - min(exec_times)) / 1000)
        max_error = "%.3f" % max(abs(e) for e in errors)
        mean_error = "%.3f" % statistics.mean(errors)

    commands_csv.writerow(
        [
            cmd_seq,
            "BREACH",
            "%.1f" % lead_ms,
            target,
            len(ready),
            len(exec_times),
            missed,
            no_reply,
            divergence,
            max_error,
            mean_error,
            retx,
            late_client or "",
        ]
    )
    stats["exec_retx"] += retx
    results.append({"divergence": divergence, "missed": missed, "no_reply": no_reply})

    text = (
        "[server] cmd %3d lead=%4.0fms exec=%d miss=%d noreply=%d divergence=%s ms"
        % (cmd_seq, lead_ms, len(exec_times), missed, no_reply, divergence)
    )
    if late_client:
        text += "  (late-test: client %d)" % late_client
    print(text, flush=True)


# ---------------------------------------------------------------- main
def run_server():
    print("[server] listening on %s:%d (UDP)" % (args.host, args.port), flush=True)

    # 1. wait for the clients (at most 60 s)
    print("[server] waiting for %d READY clients..." % args.clients, flush=True)
    ready = []
    for i in range(600):
        receive_for(0.1)
        ready = sorted(cid for cid in clients if clients[cid]["ready"])
        if len(ready) >= args.clients:
            break

    if len(ready) < args.clients:
        print("[server] not enough clients became READY - stopping")
    else:
        receive_for(WARMUP_S)  # keep answering SYNC so the clients get better
        print(
            "[server] starting %d commands for clients %s" % (args.commands, ready),
            flush=True,
        )

        # 2. the commands
        for cmd_seq in range(1, args.commands + 1):
            run_command(cmd_seq, ready)
            receive_for(GAP_MS / 1000)

        # 3. shutdown: send it 5 times, 100 ms apart, in case some are lost
        for i in range(5):
            for cid in ready:
                send(
                    encode_packet(
                        DATA, SERVER_ID, 0, now_us(), payload=b"cmd=SHUTDOWN"
                    ),
                    clients[cid]["addr"],
                )
            receive_for(0.1)


def write_summary():
    divs = [float(r["divergence"]) for r in results if r["divergence"] != ""]
    summary = dict(stats)
    summary["commands"] = len(results)
    summary["divergence_ms_min"] = min(divs) if divs else None
    summary["divergence_ms_median"] = statistics.median(divs) if divs else None
    summary["divergence_ms_max"] = max(divs) if divs else None
    summary["missed_total"] = sum(r["missed"] for r in results)
    summary["no_reply_total"] = sum(r["no_reply"] for r in results)

    with open(os.path.join(args.outdir, "server_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)

    print(
        "[server] done: commands=%d divergence median=%s max=%s ms missed=%d "
        "no_reply=%d late_injected=%d exec_retx=%d"
        % (
            summary["commands"],
            summary["divergence_ms_median"],
            summary["divergence_ms_max"],
            summary["missed_total"],
            summary["no_reply_total"],
            stats["late_injected"],
            stats["exec_retx"],
        ),
        flush=True,
    )


def close_all():
    # Save the summary and close the socket and the files (also after Ctrl+C).
    write_summary()
    sock.close()
    packets_file.close()
    commands_file.close()
    confirms_file.close()


def stop_on_sigterm(signum, frame):
    # turn "kill" / SIGTERM into the same thing as Ctrl+C
    raise KeyboardInterrupt


def main():
    try:
        signal.signal(signal.SIGTERM, stop_on_sigterm)
    except (ValueError, OSError, AttributeError):
        pass  # not supported here, Ctrl+C still works

    try:
        run_server()
    except KeyboardInterrupt:
        print("[server] interrupted - saving logs", flush=True)
    finally:
        close_all()


if __name__ == "__main__":
    main()
