# CDDAP: Coordinated Deadline-Driven Action Protocol, Version 1

## 1. Introduction

CDDAP is a compact binary application-layer protocol over UDP. A server (the time authority and coordinator) commands several clients to execute a simulated action at one common absolute timestamp. Clients first estimate their clock offset to the server with timing packets, then convert the server's absolute deadline into their own local clock and act when it arrives. Packets that arrive after their deadline are dropped and counted.

**Why a new protocol.** Existing protocols solve neighbouring problems but not this one. NTP and PTP synchronize clocks but do not trigger actions or drop expired commands. MQTT-SN and CoAP deliver messages reliably or best-effort but carry no execution deadline and no clock-offset handling. TCP retransmission would delay a late command instead of discarding it, which is wrong for a deadline-driven action. CDDAP combines clock sync, command delivery and deadline expiry in one 18-byte header.

**Assumptions and constraints.**
- UDP only; datagrams may be lost, delayed, duplicated or reordered.
- Maximum application payload: 255 bytes (project limit is 256).
- At least 4 clients per coordinated action; command lead time 300-1000 ms.
- Target accuracy: +/-15 ms execution divergence under 50 ms delay (+/-5 ms on a LAN, +/-25 ms under high jitter).
- Each node has its own, unsynchronized system clock; the server clock is the authority.
- Only the Python standard library is used. No external networking or game libraries.

**How CDDAP differs from known protocols (originality).**
1. *Piggyback timestamps:* the 64-bit microsecond timestamp is in the common header of every packet. Every server packet therefore gives the client a free lower bound on its clock offset (`offset >= server_ts - client_rx`), used to reject impossible estimates without extra packets (Section 5.5). NTP uses a dedicated packet format.
2. *Adaptive sync interval hint:* `SYNC_RESP` returns the server's recommended interval until the next sync, derived from the RTT jitter each client reports: shorter when the network is unstable, longer when it is stable (Section 5.4). NTP polling is client-driven and fixed by configuration.
3. *Combined nibble header:* version and message type share one byte, saving a byte while keeping versioning.
4. *Expire-instead-of-retry:* `EXECUTE_AT` is deliberately never retransmitted after its deadline; a miss is logged, not repaired.

## 2. Protocol Architecture

**Entities.** One *Server* (master clock, command broadcaster, verifier) and N >= 4 *Clients* (executors). The server is the single time authority. Clients never talk to each other.

**Message types** (low nibble of the first header byte):

| Value | Name           | Direction  | Purpose                                                        |
|-------|----------------|------------|----------------------------------------------------------------|
| 0     | INIT           | C -> S     | Register the client                                            |
| 1     | INIT_ACK       | S -> C     | Confirm registration, return session id                        |
| 2     | SYNC_REQ       | C -> S     | Start a timing exchange (carries t1 and the last RTT)          |
| 3     | SYNC_RESP      | S -> C     | Return t1, t2 and the interval hint; header time is t3         |
| 4     | EXECUTE_AT     | S -> C     | Absolute execution time (server clock) and Action_Command      |
| 5     | ACTION_CONFIRM | C -> S     | Execution time in server clock, or MISSED                      |
| 6     | DATA           | C <-> S    | Status text: `state=READY` (C->S), `cmd=SHUTDOWN` (S->C)       |
| 7     | ACK            | C <-> S    | Echoes SeqNum: acknowledges DATA / ACTION_CONFIRM (S->C) or EXECUTE_AT receipt (C->S) |
| 8     | ERROR          | S -> C     | Malformed packet / not initialized / unsupported               |

**Sequence flow.** A client registers with INIT and receives INIT_ACK. It runs a burst of SYNC_REQ / SYNC_RESP exchanges to estimate its RTT and clock offset, reports READY with a DATA message, and keeps syncing in the background. The server then sends EXECUTE_AT commands; the client ACKs each one, executes it at the deadline (or drops it if late) and reports with ACTION_CONFIRM. If no reply arrives within the timeout, requests are retransmitted with the RETRANSMIT flag set. The full message-by-message diagram is in Appendix A and Section 4.3.

**Client finite-state machine.** The client moves through five states (plus FAILED):
1. **CLOSED**: nothing sent yet. Sending INIT moves it to INIT_SENT.
2. **INIT_SENT**: waiting for INIT_ACK. On timeout the INIT is retransmitted; after the maximum number of retries the client goes to FAILED. On INIT_ACK it moves to SYNCING.
3. **SYNCING**: performing the SYNC_REQ / SYNC_RESP exchanges. With at least 3 samples it reports READY and moves to READY; with fewer it goes to FAILED.
4. **READY**: background SYNC continues; each EXECUTE_AT is either buffered and executed at its deadline (then ACTION_CONFIRM) or dropped as late (ACTION_CONFIRM with MISSED).
5. **DONE**: entered on `DATA cmd=SHUTDOWN` or after 15 s without any packet from the server.

The state diagram is in Appendix A.

**Server behaviour.** The server keeps a table of registered clients (address, session id, READY state, last 16 reported RTTs, seen DATA sequence numbers) and a table of commands (target, ACK set, confirms). It answers INIT, SYNC_REQ and DATA, broadcasts EXECUTE_AT once at least 4 clients are READY, retransmits it only until the deadline, verifies ACTION_CONFIRMs, replies ERROR to malformed packets or unregistered clients, and logs every packet.

## 3. Message Formats

All multi-byte fields are big-endian (network byte order). Every packet is an 18-byte header followed by 0-255 payload bytes.

**Header (18 bytes), Python `struct` format `'!BBHIBBQ'`:**

| Byte offset | Field          | Size (bits)     | struct | Description                                                          |
|-------------|----------------|-----------------|--------|----------------------------------------------------------------------|
| 0           | Version        | 4 (high nibble) | `B`    | Protocol version = 1                                                 |
| 0           | MsgType        | 4 (low nibble)  | `B`    | See table in Section 2                                               |
| 1           | Flags          | 8               | `B`    | bit 0 = RETRANSMIT; bit 1 = MISSED (ACTION_CONFIRM only); bits 2-7 reserved (0) |
| 2           | ClientID       | 16              | `H`    | 0 = server; 1-65535 = client                                         |
| 4           | SeqNum         | 32              | `I`    | Per-sender counter; replies echo the request's SeqNum. For EXECUTE_AT it is the command number, echoed by the client's ACK, ACTION_CONFIRM and the server's confirm ACK |
| 8           | Action_Command | 8               | `B`    | 0 = NONE, 1 = BREACH, 2 = ABORT. Set in EXECUTE_AT, echoed in ACTION_CONFIRM and its ACK | 
| 9           | PayloadLen     | 8               | `B`    | Payload bytes after the header (0-255)                               |
| 10          | Timestamp      | 64              | `Q`    | Sender's local clock at send time, microseconds since the Unix epoch |

Total header size: 144 bits = 18 bytes.

**Why these sizes.**
- *Timestamp, 64 bits:* microsecond resolution without overflow (a 32-bit microsecond counter wraps in about 71 minutes). Millisecond precision would not support the +/-5 ms target well.
- *SeqNum, 32 bits:* long runs of 50+ commands, each with many sync/data packets, never wrap in practice, and duplicates can be detected unambiguously.
- *ClientID, 16 bits:* up to 65,535 clients, far more than needed, at a cost of only 2 bytes.
- *PayloadLen, 8 bits:* the payload limit is 256 bytes, so one byte covers 0-255 (we use a maximum of 255).
- *Version + type in one byte:* 4 bits each give 16 versions and 16 message types.

**Payload formats.**

| Message        | Payload                                                                 | struct              |
|----------------|-------------------------------------------------------------------------|---------------------|
| INIT           | ASCII client label (e.g. `CDDAP-client`)                                | none                |
| INIT_ACK       | session id (uint32)                                                     | `'!I'`              |
| SYNC_REQ       | client's last measured RTT in us (0 = none yet); t1 is the header Timestamp | `'!I'` (4 bytes) |
| SYNC_RESP      | t1 echo (us), t2 server receive time (us), next sync interval hint (ms) | `'!QQH'` (18 bytes) |
| DATA           | ASCII `key=value;...` text: `state=READY;offset_ms=<x>` (C->S), `cmd=SHUTDOWN` (S->C) | none |
| ACK            | empty                                                                   | none                |
| ERROR          | error code (1 = malformed, 2 = not initialized, 3 = unsupported)        | `'!B'`              |
| EXECUTE_AT     | target execution time, absolute server microseconds                     | `'!Q'`              |
| ACTION_CONFIRM | execution time in server clock (us, 0 if missed), target echo (us), client offset estimate (us, signed) | `'!QQq'` (24 bytes) |

**Timing mathematics (used by SYNC).** Let t1 = client send time (client clock), t2 = server receive time (server clock), t3 = server send time (server clock), t4 = client receive time (client clock).
- Round-trip network delay: RTT = (t4 - t1) - (t3 - t2)
- Clock offset (server - client): theta = ((t2 - t1) + (t3 - t4)) / 2
- The estimate is exact if forward and return delays are equal; with asymmetric delay the error is half the asymmetry.
- A client converts a server time T to its own clock as T - theta.

**Sample message** (DATA from client 1, SeqNum 5, payload `reading=42;state=READY`, 40 bytes total):
```
16 00 00 01 00 00 00 05 00 16 00 06 43 8d 4b b7 08 00 | 72 65 61 64 69 6e 67 3d 34 32 3b 73 74 61 74 65 3d 52 45 41 44 59
|  |  |____| |___________| |  |  |________________|     |__________ payload (22 bytes, ASCII) ___________|
|  |  |       SeqNum=5     |  |   Timestamp (us)
|  |  ClientID=1           |  PayloadLen=22
|  Flags=0                 Action=0
Ver=1, Type=6 (DATA) -> 0x16
```
Built with: `struct.pack('!BBHIBBQ', 0x16, 0, 1, 5, 0, 22, ts_us) + payload`.

**Fragmentation / variable length.** Payloads are variable length, described by PayloadLen. There is no fragmentation: every message fits one datagram (at most 273 bytes). Packets whose actual size differs from `18 + PayloadLen`, with an unknown version, or with an unknown type are rejected (ERROR code 1).

## 4. Communication Procedures

**4.1 Session start.**
1. Client -> `INIT` (seq 0). Server registers the ClientID and replies `INIT_ACK` with a session id. If no reply arrives within 300 ms, the client retransmits with the RETRANSMIT flag (max 5 retries, then FAILED). A repeated INIT from a known client gets the same session id again.
2. The client sends 8 quick `SYNC_REQ`s (30 ms apart) to fill its offset filter.
3. The client sends `DATA "state=READY;offset_ms=<x>"` and waits for `ACK`. The server marks it READY.
4. The server waits until at least 4 clients are READY, then waits 2 s more (warm-up) so the rolling filters fill.

**4.2 Continuous synchronization.** Each client keeps sending `SYNC_REQ` every *interval* ms from its main loop, between commands. The interval comes from the `SYNC_RESP` hint (Section 5.4). Each request carries the client's last measured RTT (4-byte payload), so the server can track that client's jitter.

**4.3 Coordinated command (one cycle).**
```
Server                                            Client k
  | target = now + lead  (lead in [300,1000] ms)     |
  |--- EXECUTE_AT (seq=cmd, action=BREACH, target) ->|  ACK receipt immediately
  |<-- ACK (seq=cmd) --------------------------------|  local = target - offset
  |    (no ACK -> retransmit until deadline only)    |  buffer, sleep, spin
  |                                                  |  ... execute at local ...
  |<-- ACTION_CONFIRM (seq=cmd, exec_srv, target) ---|
  |--- ACK (seq=cmd, action=BREACH) ---------------->|
  | divergence = max(exec) - min(exec)               |
```
The confirm ACK echoes the Action field, so the client can tell it apart from an ACK of a DATA message with the same sequence number.

**4.4 Late command.** If `rx_local >= target - offset` when `EXECUTE_AT` arrives, the client does not execute. It logs `MISSED_LATE` with how late the packet was, increments `deadline_miss_count`, ACKs receipt, and sends `ACTION_CONFIRM` with the MISSED flag (bit 1) and exec time 0. The server records the client as MISSED, not as a failure to reply.

**4.5 Error handling.**
| Situation | Handling |
|---|---|
| Malformed datagram (short, bad version or type, length mismatch, bad payload) | Server replies `ERROR` code 1 and the packet is ignored |
| Packet from an unregistered client | `ERROR` code 2 (client must INIT) |
| Unsupported message type | `ERROR` code 3 |
| Duplicate `EXECUTE_AT` (retransmission) | Client re-ACKs it but never executes twice (set of seen command seqs) |
| Duplicate `ACTION_CONFIRM` | Server re-ACKs it and counts it once |
| `EXECUTE_AT` before the client is synced | Dropped as `MISSED_UNSYNCED` and reported with the MISSED flag |
| Client cannot sync (fewer than 3 samples) | Client gives up and is never READY |
| Missing confirm | Server waits 1.5 s after the deadline, then records `NO_REPLY` |

**4.6 Shutdown.** After the last command the server sends `DATA "cmd=SHUTDOWN"` to each client 5 times, 100 ms apart, to survive loss. As a fallback, a client stops by itself if it hears nothing from the server for 15 s.

## 5. Reliability & Performance Features

**5.1 Selective reliability.** INIT, DATA, SYNC and ACTION_CONFIRM use stop-and-wait retransmission (timeout 300 ms, or 3 × RTT for SYNC if larger). EXECUTE_AT uses *expire-instead-of-retry*: the server retransmits only to clients that have not ACKed it, and only until 5 ms before the deadline. A command that cannot arrive in time is useless, so it is never repaired after the deadline.

**5.2 EXECUTE_AT retransmission timeout.** This is computed per client from the RTTs the client reports:
`RTO = mean(RTT) + 4 * stdev(RTT)`, with a minimum of 50 ms (100 ms before 2 samples exist). This is the classic `estimated_RTT + 4 * dev_RTT` rule. In the bursty loss runs, these retransmissions recovered lost EXECUTE_ATs before their deadlines.

**5.3 Offset estimation (rolling, RTT-filtered).** For each exchange: `RTT = (t4-t1) - (t3-t2)` and `theta = ((t2-t1) + (t3-t4)) / 2`. The error of one sample equals half the forward/return delay asymmetry, so it is at most RTT/2. The client keeps the last **16** samples, sorts them by RTT, and **averages the offsets of the 8 lowest-RTT samples**. Low-RTT samples had little queueing in either direction, so they are the most symmetric. Under `delay 40ms 20ms` this kept the offset error between 3.4 and 6.1 ms, even though single samples can be wrong by up to ±20 ms.

**5.4 Adaptive sync interval (original mechanism 1).** The server keeps each client's last 16 reported RTTs and returns
`interval = 1000 / (1 + stdev_RTT / 5 ms)`, clamped to [200, 1000] ms.
A stable LAN gets about 1000 ms. Under 15 ms of jitter (our jitter scenario, with RTT variance between 180 and 320 ms², median about 240 ms²) the interval drops to the 200 ms floor. More samples arrive exactly when single samples are worst.

**5.5 Piggyback lower bound (original mechanism 2).** Every server packet carries its send time in the header. For any server packet, `offset >= server_ts - client_rx`, because one-way delay is never negative. The client tracks the maximum of this bound over its recent packets. If the filtered estimate ever falls below it, the estimate is provably wrong and is raised to the bound. This costs no extra packets.

**5.6 Precise execution.** The client keeps a buffered command in a list and checks it in its main loop every few ms. Once the deadline is less than 50 ms away, it re-reads the offset estimate, which may have improved since the command arrived. It sleeps until 3 ms before (20 ms on Windows, where the sleep resolution is about 15 ms), then busy-waits until the exact instant. The measured scheduling error is under 0.5 ms (see the baseline results).

## 6. Experimental Evaluation Plan

**Setup.** One machine (Windows 11 + WSL2 Ubuntu, Python 3, standard library only). One server and 4 clients run on 127.0.0.1, port 9999. Each client has a deliberately wrong clock: +0, +150, -90 and +400 ms. netem is applied to `lo`, so every packet is delayed or dropped once.

**Scenarios (each: 50 commands per run, 5 runs, seeds 1 to 5, lead 300 to 1000 ms drawn from the seed).**
| Scenario | netem command | Pass criterion |
|---|---|---|
| Baseline | none | divergence ≤ 5 ms |
| Symmetric delay | `sudo tc qdisc add dev lo root netem delay 50ms` | \|exec - target\| ≤ 15 ms |
| High jitter | `sudo tc qdisc add dev lo root netem delay 40ms 20ms` | \|exec - target\| ≤ 25 ms |
| Bursty loss | `sudo tc qdisc add dev lo root netem loss 5% 10%` | every late packet dropped, no double execution |

Remove with `sudo tc qdisc del dev lo root`. `netem.sh` applies and removes each profile. On Windows without WSL, Clumsy can add lag, jitter and drop by hand with `--no-netem`.

**Late-packet test.** On a LAN, loss alone almost never makes a packet arrive late, because a retransmission still arrives in time. So in the bursty loss scenario the server holds back one client's copy of EXECUTE_AT until 20 ms after the deadline for about 10% of commands. This simulates a packet stuck in a queue. These copies are marked `LATE-TEST` in `server_packets.csv` and `late_injected_client` in `commands.csv`.

**Metrics.**
- `execution_divergence_ms`: latest minus earliest execution per command. It is computed from each client's *real* clock reading at execution time (all processes share one host), so offset errors cannot hide. The server also computes it from the reported times in `commands.csv`.
- `calculated_clock_offset`: the filtered offset over time per client (`client_<id>_sync.csv`). Its error equals the estimate + skew.
- `deadline_miss_count`: per client (`client_<id>_summary.json`, `MISSED_LATE` rows in `client_<id>_events.csv`).
- `rtt_variance`: variance of the RTTs in the sync window (`client_<id>_summary.json`).

**Automation and data.** `sudo python3 run_experiments.py --pcap` runs everything. Each run writes into `results/<time>_experiments/<scenario>_run<k>_seed<s>/`, and runs 1 and 2 of each scenario also save a `.pcap`. `runs.csv` holds one row per run, `summary.csv` holds min, median and max over the 5 runs, and `netem_commands.txt` lists the exact tc commands.

**Results (5 runs each, min / median / max).**
| Scenario | Divergence median (ms) | Worst \|error\| (ms) | Offset error max (ms) | Deadline misses | Result |
|---|---|---|---|---|---|
| Baseline | 0.010 / 0.013 / 0.015 | 0.05 / 0.30 / 0.44 | 0.022 / 0.025 / 0.034 | 0 | 5/5 PASS |
| Delay 50 ms | 0.017 / 0.029 / 0.036 | 0.05 / 0.13 / 0.60 | 0.010 / 0.020 / 0.042 | 0 | 5/5 PASS |
| Jitter 40±20 ms | 4.95 / 5.38 / 6.04 | 6.38 / 8.00 / 8.42 | 3.36 / 3.51 / 6.11 | 0 | 5/5 PASS |
| Bursty loss | 0.009 / 0.011 / 0.015 | 0.03 / 0.06 / 0.40 | 0.020 / 0.027 / 0.031 | 2 / 4 / 8 | 5/5 PASS (22/22 late dropped) |

Source: `results/20261219_000911_experiments/summary.csv` and `runs.csv`.

**Interpretation.** Symmetric delay barely changes accuracy, because the NTP formula cancels equal forward and return delays exactly. Jitter is the only impairment that hurts, because it makes individual samples asymmetric. The RTT filter keeps the error to a few ms, well inside ±25 ms. Loss does not affect accuracy: lost SYNCs are simply missing samples, and lost EXECUTE_ATs are retransmitted before the deadline. In the bursty loss runs every injected late copy was detected and dropped (22 injected, 22 MISSED_LATE, no double execution), and 32 EXECUTE_ATs lost by netem were recovered by retransmission before their deadlines.

## 7. Example Use Case Walkthrough

Run `delay50_run1_seed1` of `results/20261219_000911_experiments` (netem `delay 50ms` on `lo`, 4 clients). The trace follows
client 1 (skew 0 ms). Times are in ms relative to the client's INIT
(t = 0 at 1797631993988.297 ms Unix time). Source: `client_1_packets.csv`, `client_1_sync.csv`,
`client_1_events.csv`, `commands.csv` and `delay50_run1.pcap`.

| t (ms) | Dir | Message | Seq | Size (B) | Details |
|---|---|---|---|---|---|
| 0.00 | C->S | INIT | 0 | 30 | 18 B header + 12 B label "CDDAP-client" |
| 50.14 | S | INIT_ACK sent | 0 | 22 | server header timestamp |
| 100.44 | S->C | INIT_ACK received | 0 | 22 | 50 ms one-way delay, as configured |
| 101.72 | C->S | SYNC_REQ | 1 | 22 | t1 = 101.72 |
| 151.96 | S | SYNC_RESP sent | 1 | 36 | t3 = 151.96 (t2 is just before) |
| 202.26 | S->C | SYNC_RESP received | 1 | 36 | t4 = 202.26 -> RTT = 100.41 ms, offset sample = -0.065 ms |
| ... | | 7 more SYNCs, then READY, then background SYNC | | | filter converges to offset -0.010 ms |
| 3278.99 | S | EXECUTE_AT sent | cmd 1 | 26 | action BREACH, lead 394.1 ms, target = 3673.02 |
| 3329.26 | S->C | EXECUTE_AT received | cmd 1 | 26 | 343.8 ms before the deadline -> buffered, ACK sent |
| 3673.03 | C | **executed** | cmd 1 | | local target = target + 0.010 ms; scheduling error 0.002 ms |
| 3673.34 | C->S | ACTION_CONFIRM | cmd 1 | 42 | exec time in server clock = target + 0.001 ms |
| 3773.97 | S->C | ACK (action BREACH) | cmd 1 | 18 | confirm acknowledged |

Server result for command 1 (`commands.csv`): 4 of 4 executed, 0 missed,
reported divergence 0.001 ms, no EXECUTE_AT retransmissions needed.
Real-clock error of client 1 = 1797631997661332 - 1797631997661318 = +0.014 ms.

**Observations.** The first SYNC sample was already within 0.07 ms. The remaining error
came from Python scheduling on each side, not from the network: the 50 ms delay is symmetric and
cancels in the offset formula. The 16-sample filter then brought the estimate to -0.010 ms.
The command arrived 344 ms early, which is well over the delay, so it was buffered, not late.

**pcap excerpt.** In Wireshark, open `delay50_run1.pcap` and filter with
`udp.port == 9999 && data.data[0] == 0x14` to show EXECUTE_AT packets.
The first one's UDP payload is:
```
14 00 00 00 00 00 00 01 01 08 00 06 62 ef d0 a2 4d 5a | 00 06 62 ef d0 a8 50 86
|  |  |___| |_________| |  |  |___________________|     |_____________________|
|  |  Client=0 Seq=1   |  PayloadLen=8  Timestamp        target_us = 1797631997661318
|  Flags=0             Action=1 (BREACH)   (server send time = 1797631997267290)
Ver=1, Type=4 (EXECUTE_AT) -> 0x14
```
Its matching ACTION_CONFIRM starts with `15 00 00 01 00 00 00 01 01 18` (Type 5, client 1,
seq 1, BREACH, 24-byte payload: exec time, target echo, offset in us).

## Appendix A: Diagrams

**A.1 Sequence flow**
```
 Client                                   Server
   |--- INIT (seq 0) ---------------------->|  register client
   |<-- INIT_ACK (seq 0, session id) -------|
   |--- SYNC_REQ (seq 1, ts=t1) ----------->|  t2 = receive time
   |<-- SYNC_RESP (seq 1, ts=t3,            |
   |      payload: t1, t2, interval hint) --|  client notes t4, computes RTT + offset
   |        ... repeated N times ...        |
   |--- DATA (seq k, payload) ------------->|
   |<-- ACK (seq k) ------------------------|
   |        (no ACK within timeout -> retransmit with RETRANSMIT flag)
```

**A.2 Client state machine**
```
            send INIT                 INIT_ACK              >= 3 sync samples,
 [CLOSED] ------------> [INIT_SENT] ------------> [SYNCING] --- READY ACKed --> [READY]
                          |                          |                             |
                          | timeout: retransmit;     | < 3 samples after           | SHUTDOWN, or
                          | after 5 retries          | the initial burst           | 15 s silence
                          v                          v                             v
                       [FAILED] <--------------------+                          [DONE]

 Inside [READY] (one main loop, no threads):
   - background SYNC every <hint> ms (adaptive interval) -> update rolling offset
   - on EXECUTE_AT:  ACK receipt
       duplicate seq                -> ignore (never executed twice)
       rx >= target - offset        -> DROP, deadline_miss_count++, ACTION_CONFIRM(MISSED)
       otherwise                    -> buffer, execute at target - offset, ACTION_CONFIRM(exec time)
   - ACTION_CONFIRM is retransmitted until the server's ACK arrives
```