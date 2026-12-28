# CDDAP: Coordinated Deadline-Driven Action Protocol, Version 1

<div class="meta">

**Final Mini-RFC** · CSE361 Computer Networks, Fall 2026 · Project 3 (Synchronized Tactical Breach)

Youssef Atef Ibrahim Abd-Elkadder Elnaggar (23P0341) · Shrouk Gamil Aboud (2201086) · Kirollos Elkess Antonious Louiz Hanna (2300411) · Zeyad Magdy Mostafa Ibrahem (18P4163) · Mohamed Ashraf Salah Metwally Abdallah (23P0185)

</div>

## 1. Introduction

CDDAP is a compact binary application-layer protocol over UDP. One server, the time authority and coordinator, makes several clients execute a simulated action at the same absolute instant. The network cannot deliver a command to every client at the same moment, so CDDAP sends the command early, together with a future execution time. Each client estimates the offset between its own clock and the server clock, converts the deadline to local time, and acts when that time arrives. A command that arrives after its deadline is dropped and counted.

**1.1 Why a new protocol.** Clock synchronization protocols (NTP, PTP) do not carry commands, and messaging protocols (MQTT-SN, CoAP) do not carry an execution time tied to a synchronized clock. TCP would retransmit a late command instead of discarding it, and its in-order delivery would hold back newer commands behind the late one. CDDAP combines clock synchronization, command delivery and deadline expiry behind one 18-byte header.

**1.2 Assumptions and constraints.**

- UDP only. Datagrams may be lost, delayed, duplicated or reordered. The protocol was tested with netem set to 5% loss.
- Application payload is at most 255 bytes (project limit: 256), so a datagram never exceeds 273 bytes and is never fragmented.
- A coordinated action needs at least 4 clients. The command lead time is 300 to 1000 ms.
- Accuracy targets: clients within 5 ms of each other on a LAN, and execution within ±15 ms of the target under 50 ms delay and ±25 ms under high jitter.
- Client clocks may be wrong by any constant amount. The server clock is the reference.
- Only the Python standard library is used, with no external networking or game libraries.

**1.3 How CDDAP differs from known protocols (originality).**

| Protocol | What it provides | What CDDAP does differently |
|---|---|---|
| NTP [2] | Four-timestamp offset exchange, minimum-delay filter; the client adapts its own poll interval | Uses the same offset formula, but averages the best 8 of 16 samples, lets the *server* set the sync interval, and carries commands |
| PTP [3] | Sub-microsecond synchronization, often with hardware timestamps | Needs no special hardware; adds commands, deadlines and confirmations |
| MQTT-SN [4] | Publish/subscribe with QoS levels through a gateway | No broker or topics; every command has an absolute execution time |
| CoAP [5] | Request/response; confirmable messages are retransmitted with exponential backoff | Retransmission is bounded by the command's deadline, not by a retry count |

The original mechanisms and field definitions are:

1. **Adaptive sync interval hint** (Section 5.4). Each client reports its last RTT in `SYNC_REQ`. The server turns the measured jitter into a recommended interval and returns it in `SYNC_RESP`.
2. **Piggyback offset bound** (Section 5.5). The 64-bit timestamp is in the common header of every packet, so any server packet gives the client a lower bound on its clock offset at no extra cost.
3. **Expire-instead-of-retry** (Section 5.2). `EXECUTE_AT` is retransmitted only while it can still be useful. After the deadline a miss is reported, not repaired.

## 2. Protocol Architecture

**2.1 Entities.** There is one *server* (master clock, command sender, verifier) and N ≥ 4 *clients* (executors). Clients never talk to each other. The protocol is sessionful: a client must register before anything else is accepted. "Broadcast" means that the server sends one unicast copy of the command to each READY client, so that each copy can be acknowledged and retransmitted separately.

**2.2 Message types** (low nibble of the first header byte).

| Value | Name | Direction | Purpose |
|---|---|---|---|
| 0 | INIT | C → S | Register the client |
| 1 | INIT_ACK | S → C | Confirm registration, return the session id |
| 2 | SYNC_REQ | C → S | Start a timing exchange (t1 and the last RTT) |
| 3 | SYNC_RESP | S → C | Return t1, t2 and the interval hint; the header timestamp is t3 |
| 4 | EXECUTE_AT | S → C | Action command and its absolute execution time (server clock) |
| 5 | ACTION_CONFIRM | C → S | Execution time in server clock, or the MISSED flag |
| 6 | DATA | both | Status text: `state=READY` (C → S), `cmd=SHUTDOWN` (S → C) |
| 7 | ACK | both | Acknowledges DATA and ACTION_CONFIRM (S → C) or EXECUTE_AT (C → S) |
| 8 | ERROR | S → C | Malformed packet, client not initialized, or unsupported message |

**2.3 Sequence flow.** Figure 1 shows a complete session for one client.

![Figure 1. Message sequence of one session. Every other client runs the same exchange in parallel.](figures/sequence.svg)

**2.4 Client finite-state machine.** Figure 2 shows the client states. The client is a single loop without threads, so background synchronization, command buffering and confirmation retransmission all happen inside READY.

![Figure 2. Client finite-state machine and the handling of EXECUTE_AT inside READY.](figures/fsm.svg)

**2.5 Server behaviour.** The server is also a single loop. It keeps a client table (address, session id, READY state, last 16 reported RTTs, DATA sequence numbers already seen) and a command table (target, clients that acknowledged, confirmations). It waits for the clients, runs the commands one after another, and logs every packet.

## 3. Message Formats

Every packet is an 18-byte header followed by 0 to 255 payload bytes. All multi-byte fields are big-endian (network byte order).

**3.1 Header.** Python format: `struct.pack('!BBHIBBQ', ver_type, flags, client_id, seq, action, payload_len, timestamp)`

| Byte offset | Field | Size (bits) | struct | Description |
|---|---|---|---|---|
| 0 | Version | 4 (high nibble) | `B` (shared) | Protocol version = 1 |
| 0 | MsgType | 4 (low nibble) | `B` (shared) | See Section 2.2 |
| 1 | Flags | 8 | `B` | bit 0 = RETRANSMIT; bit 1 = MISSED (ACTION_CONFIRM only); bits 2-7 reserved, sent as 0 |
| 2 | ClientID | 16 | `H` | 0 = server; 1-65535 = client |
| 4 | SeqNum | 32 | `I` | Client counter for INIT, SYNC_REQ and DATA; replies echo it. For EXECUTE_AT, its ACK and ACTION_CONFIRM it is the command number |
| 8 | Action_Command | 8 | `B` | 0 = NONE, 1 = BREACH, 2 = ABORT (reserved: a client ignores it, see Section 8). Echoed in ACTION_CONFIRM and its ACK |
| 9 | PayloadLen | 8 | `B` | Number of payload bytes after the header |
| 10 | Timestamp | 64 | `Q` | Sender's clock at send time, microseconds since the Unix epoch |

The total is 144 bits = 18 bytes.

**3.2 Why these sizes.**

- *Timestamp, 64 bits:* microsecond resolution without overflow. A 32-bit microsecond counter would wrap after about 71 minutes.
- *SeqNum, 32 bits:* never wraps in a realistic session, so duplicates are recognized without ambiguity.
- *ClientID, 16 bits:* 65,535 clients. One byte would limit the protocol to 255.
- *PayloadLen, 8 bits:* covers 0-255, which matches the 256-byte project limit.
- *Flags, 8 bits:* two bits are used and six are reserved, so new flags do not change the header size.
- *Action_Command, 8 bits:* three values are defined. A whole byte leaves room for more actions and keeps the field byte-aligned.
- *Version and MsgType, 4 bits each:* 16 versions and 16 types in one byte. Nine types are used.

**3.3 Payloads.**

| Message | Payload | struct | Total size (bytes) |
|---|---|---|---|
| INIT | ASCII label `CDDAP-client` | none | 30 |
| INIT_ACK | session id | `!I` | 22 |
| SYNC_REQ | client's last RTT in µs (0 = none yet) | `!I` | 22 |
| SYNC_RESP | t1 echo (µs), t2 (µs), next sync interval (ms) | `!QQH` | 36 |
| EXECUTE_AT | target time, server clock (µs) | `!Q` | 26 |
| ACTION_CONFIRM | execution time in server clock (µs, 0 if missed), target echo (µs), client offset (µs, signed) | `!QQq` | 42 |
| DATA | ASCII `state=READY;offset_ms=<x>` or `cmd=SHUTDOWN` | none | variable |
| ACK | empty | none | 18 |
| ERROR | code: 1 = malformed, 2 = not initialized, 3 = unsupported | `!B` | 19 |

**3.4 Sample message.** This is the READY message of client 1, taken from `delay50_run1.pcap` (46 bytes):

```
16 00 0001 00000009 00 1c 000662efd081ce0d | 73746174653d52454144593b6f66667365745f6d733d2d302e303339
|  |  |    |        |  |  |                  payload, 28 bytes ASCII: "state=READY;offset_ms=-0.039"
|  |  |    |        |  |  Timestamp = 1797631995137549 us
|  |  |    |        |  PayloadLen = 28
|  |  |    SeqNum=9 Action = 0 (NONE)
|  |  ClientID = 1
|  Flags = 0
Version = 1, MsgType = 6 (DATA)
```

**3.5 Variable length and fragmentation.** A receiver rejects any datagram that is shorter than 18 bytes, whose size is not 18 + PayloadLen, whose version, type or action is unknown, or whose payload size does not match its type (Section 3.3). There is no fragmentation (Section 1.2).

## 4. Communication Procedures

**4.1 Session start.**

1. The client sends `INIT` (seq 0). The server registers the ClientID and replies `INIT_ACK` with a session id. A repeated INIT returns the same session id.
2. The client performs 8 `SYNC_REQ`/`SYNC_RESP` exchanges, with a 30 ms pause after each, to fill its offset filter. It needs at least 3 successful samples to continue.
3. The client sends `DATA "state=READY;offset_ms=<x>"` and waits for the `ACK`.
4. The server waits up to 60 s for 4 READY clients, stops if there are fewer, and otherwise waits 2 s more so that the filters receive extra samples.

**4.2 Continuous synchronization.** In READY the client starts a new exchange every *interval* ms, using the latest hint from the server. It does not start one when a buffered command is less than 150 ms from its deadline, because a reply that arrives during execution would be timestamped late.

**4.3 Coordinated command.**

1. The server draws a lead time in [300, 1000] ms, computes `target = now + lead`, and sends `EXECUTE_AT` (seq = command number) to each READY client.
2. Each client replies `ACK` immediately, computes `local_target = target − offset`, and buffers the command.
3. The server retransmits to each client that has not acknowledged, until 5 ms before the deadline.
4. Each client executes when its clock reaches `local_target`, then sends `ACTION_CONFIRM` with its execution time.
5. The server replies with an `ACK` that echoes the action. A non-zero action tells the client that this ACK belongs to a confirmation and not to a DATA message with the same number.
6. The server computes `divergence = max(exec) − min(exec)`, waits 200 ms, and starts the next command.

**4.4 Late command.** If `EXECUTE_AT` arrives when the local clock is already at or past `target − offset`, the client does not execute it. It acknowledges receipt, logs `MISSED_LATE` with the lateness, increments `deadline_miss_count`, and sends `ACTION_CONFIRM` with the MISSED flag and execution time 0. The server records the client as MISSED, which is different from giving no reply.

**4.5 Error recovery.**

| Situation | Handling |
|---|---|
| Malformed datagram or payload | Server replies `ERROR` code 1 and ignores the packet; a client ignores it silently |
| Packet from an unregistered client | Server replies `ERROR` code 2 |
| Valid type that the server does not accept | Server replies `ERROR` code 3 |
| Lost INIT, SYNC, DATA or ACTION_CONFIRM | Client retransmits it with the RETRANSMIT flag (Section 5.1) |
| Duplicate `EXECUTE_AT` | Client acknowledges again but never executes a command number twice |
| Duplicate DATA or `ACTION_CONFIRM` | Server acknowledges again and counts it once |
| Reordered packets | Replies are matched by SeqNum, and commands use absolute times, so arrival order does not change the result |
| Missing confirmation | Server waits up to 1.5 s after the deadline, then records `NO_REPLY` |

**4.6 Shutdown.** After the last command the server sends `DATA "cmd=SHUTDOWN"` to each client 5 times, 100 ms apart, because this message is not acknowledged. A client that receives nothing for 15 s also stops by itself. Both programs save their logs on Ctrl+C or SIGTERM.

## 5. Reliability & Performance Features

**5.1 Selective reliability and timers.** Each message type gets only the reliability it needs. There is no sliding window: a client has at most one outstanding request in the stop-and-wait phases and one outstanding SYNC in READY.

| Message | Retransmission timeout | Limit |
|---|---|---|
| INIT, DATA (READY) | 300 ms | 5 retransmissions |
| SYNC_REQ | 300 ms; in READY max(300 ms, 3 × last RTT) | 2 retransmissions, then the sample is skipped |
| ACTION_CONFIRM | 300 ms | 5 retransmissions |
| EXECUTE_AT | adaptive RTO (Section 5.2) | 5 ms before the deadline |

The fixed 300 ms is three times the 100 ms RTT of the 50 ms delay scenario. A retransmitted SYNC_REQ carries a new t1, and SYNC_RESP echoes the t1 that it answers. The RTT is therefore correct even when the reply belongs to an earlier attempt.

**5.2 EXECUTE_AT: expire instead of retry.** The server computes a timeout for each client from its last 16 reported RTTs:

`RTO = max(50 ms, mean(RTT) + 4 × stdev(RTT))`, or 100 ms before 2 samples exist.

The form follows the retransmission timer of TCP [6], with a plain mean and standard deviation over a window instead of smoothed averages. The deadline limits the number of attempts. With the shortest lead (300 ms) and a LAN RTT, the first copy and about 5 retransmissions fit before the deadline. With a 100 ms RTT, about 3 copies can still arrive in time. If losses are independent at 5%, the chance that all 3 are lost is about 0.05³ ≈ 0.01%.

**5.3 Clock offset estimation.** Let t1 = client send time, t2 = server receive time, t3 = server send time and t4 = client receive time. t1 and t4 use the client clock; t2 and t3 use the server clock.

- `RTT = (t4 − t1) − (t3 − t2)`
- `offset = ((t2 − t1) + (t3 − t4)) / 2` (server clock minus client clock)

If the forward delay is d_f and the return delay is d_b, the error of one sample is `(d_f − d_b) / 2`. It is zero when the path is symmetric and never larger than RTT/2. The client keeps the last **16** samples and averages the offsets of the **8 with the lowest RTT**, because a low RTT leaves little room for asymmetry [7]. NTP instead selects the single minimum-delay sample out of 8. Under `delay 40ms 20ms`, once the window was full, the median error was 6.0 ms for single samples and 1.9 ms for the filtered estimate (95th percentile 16.0 and 5.6 ms).

**5.4 Adaptive sync interval (original mechanism 1).** The server computes the hint from the standard deviation of the client's last 16 RTTs:

`interval = 1000 ms / (1 + stdev(RTT) / 5 ms)`, limited to the range [200, 1000] ms.

The interval halves when the jitter reaches 5 ms, which is the strictest accuracy target. In our runs the median hint was 958 ms on the clean LAN and 241 ms under jitter, so clients collected samples about four times as often when each sample was less reliable. The cost stays low: SYNC traffic averaged 68 bytes/s per client on the LAN and 175 bytes/s under jitter, without IP and UDP headers.

**5.5 Piggyback offset bound (original mechanism 2).** One-way delay cannot be negative, so every server packet proves that `offset ≥ header_timestamp − receive_time`. The client keeps this bound for the last 16 server packets. If the filtered estimate is below the largest bound, it is impossible and is raised to the bound. This is a safety check for paths whose return delay suddenly grows. It did not have to correct any estimate in our 20 runs (`piggyback_corrections` = 0), because the filtered error always stayed smaller than the return delay of the fastest packets.

**5.6 Precise execution.** When a buffered deadline is less than 50 ms away, the client reads its newest offset estimate, sleeps until 3 ms before the deadline (20 ms on Windows, where sleep is coarser), and then busy-waits. Over all 20 runs the 99th percentile of the scheduling error was below 0.04 ms, and the worst case was 0.60 ms.

## 6. Experimental Evaluation Plan

**6.1 Setup.** One server and 4 clients run on one machine (Windows 11 with WSL2 Ubuntu, Python 3) over 127.0.0.1, port 9999. The clients' clocks are made wrong on purpose by 0, +150, −90 and +400 ms. netem is applied to `lo`, so it affects each direction once and `delay 50ms` gives an RTT of about 100 ms. The baseline run without netem is the reference for the other scenarios.

**6.2 Scenarios.** Each scenario has 5 runs (seeds 1 to 5) of 50 commands.

| Scenario | netem command (Linux) | Pass criterion |
|---|---|---|
| Baseline | none | divergence ≤ 5 ms |
| Symmetric delay | `sudo tc qdisc add dev lo root netem delay 50ms` | \|exec − target\| ≤ 15 ms |
| High jitter | `sudo tc qdisc add dev lo root netem delay 40ms 20ms` | \|exec − target\| ≤ 25 ms |
| Bursty loss | `sudo tc qdisc add dev lo root netem loss 5% 10%` | every late packet dropped, no double execution |

In every scenario each client must also execute every command, except the late ones that it drops.

`sudo tc qdisc del dev lo root` removes the impairment. On Windows without WSL, use Clumsy to add lag and drop, and start the runner with `--no-netem`.

**6.3 Late-packet test.** Loss alone rarely makes a command late, because the retransmission still arrives in time. In the bursty loss scenario the server therefore holds back one client's copy for about 10% of the commands and sends it 20 ms after the deadline. These copies are marked `LATE-TEST` in `server_packets.csv`.

**6.4 Metrics.**

- `execution_divergence_ms`: latest minus earliest execution of a command. The test runner uses the host's real clock, which all processes share, so an error in a client's offset estimate is included.
- `calculated_clock_offset`: the filtered offset of each client over time (`client_<id>_sync.csv`). The true value is known from the configured clock error.
- `deadline_miss_count`: commands dropped because they arrived late.
- `rtt_variance`: variance of the RTTs in the 16-sample window.

**6.5 Automation.** `sudo python3 run_experiments.py --pcap` applies netem, runs all scenarios, and writes `runs.csv`, `summary.csv`, `netem_commands.txt` and the logs of each run to `results/<date_time>_experiments/`. It also saves a pcap for runs 1 and 2 of each scenario. The seed fixes the lead times and the late-packet choices, but not netem's own random losses and delays.

**6.6 Results** (5 runs, min / median / max; source: `results/20261219_000911_experiments/summary.csv`).

| Scenario | Median divergence of a run (ms) | Largest divergence of a run (ms) | Largest \|exec − target\| (ms) | Misses per run | Result |
|---|---|---|---|---|---|
| Baseline | 0.010 / 0.013 / 0.015 | 0.032 / 0.080 / 0.465 | 0.046 / 0.303 / 0.444 | 0 | 5/5 PASS |
| Delay 50 ms | 0.017 / 0.029 / 0.036 | 0.063 / 0.158 / 0.621 | 0.050 / 0.125 / 0.604 | 0 | 5/5 PASS |
| Jitter 40 ± 20 ms | 4.954 / 5.375 / 6.043 | 9.084 / 12.029 / 13.882 | 6.384 / 7.999 / 8.415 | 0 | 5/5 PASS |
| Bursty loss | 0.009 / 0.011 / 0.015 | 0.026 / 0.069 / 0.428 | 0.033 / 0.055 / 0.398 | 2 / 4 / 8 | 5/5 PASS |

**6.7 Interpretation.** A symmetric delay cancels in the offset formula, so 50 ms of delay costs almost no accuracy. Jitter is the only impairment that matters, because it makes individual samples asymmetric. The filter keeps the largest execution error at 8.4 ms, inside the ±25 ms limit. In the bursty loss runs all 22 late copies were dropped and nothing was executed twice. The server sent 32 `EXECUTE_AT` retransmissions: 17 delivered a command whose first copy was lost, and 15 followed a lost ACK and were ignored as duplicates.

## 7. Example Use Case Walkthrough

The trace follows client 1 (clock error 0 ms) in `delay50_run1_seed1`, with `delay 50ms` on `lo`. Times are in ms after the client's INIT, which was sent at Unix time 1797631993.988297 s.

| t (ms) | At | Event | Seq | Bytes | Explanation |
|---|---|---|---|---|---|
| 0.00 | Client | INIT sent | 0 | 30 | Header 18 + label 12 |
| 100.44 | Client | INIT_ACK received | 0 | 22 | 50 ms in each direction |
| 101.72 | Client | SYNC_REQ sent | 1 | 22 | t1 |
| 151.96 | Server | SYNC_RESP sent | 1 | 36 | t3; t2 is 0.11 ms earlier |
| 202.23 | Client | SYNC_RESP received | 1 | 36 | t4; RTT = 100.41 ms, first offset = −0.065 ms |
| 1149.42 | Client | DATA READY sent | 9 | 46 | After 8 samples, offset = −0.039 ms |
| 3278.99 | Server | EXECUTE_AT sent | 1 | 26 | BREACH, lead 394.1 ms, target = 3673.02 |
| 3329.23 | Client | EXECUTE_AT received | 1 | 26 | 343.8 ms before the deadline: acknowledged and buffered |
| 3673.03 | Client | **BREACH executed** | 1 | | 0.014 ms after the target, by the real clock |
| 3673.34 | Client | ACTION_CONFIRM sent | 1 | 42 | Reported time = target + 0.001 ms |
| 3773.97 | Client | ACK received | 1 | 18 | Action = BREACH, so the confirmation is complete |

The command took 50 ms to arrive, but it was sent 394 ms before the deadline, so the client had time to buffer it. Its offset estimate at that moment was −0.010 ms, so the local target differed from the server target by only 0.01 ms. All 4 clients executed command 1 and no retransmission was needed. Appendix A shows the packet bytes and a second trace with a lost packet.

## 8. Limitations & Future Work

- **Path asymmetry cannot be detected.** The offset formula assumes equal delays in both directions. A constant difference of 20 ms between them would cause a 10 ms error that no filter over the same path can remove. Our netem scenarios are symmetric on average, so they do not test this case. *Future work:* test different delays per direction and add an upper offset bound from client-to-server packets.
- **The server cannot verify true divergence by itself.** `ACTION_CONFIRM` reports time through the client's own offset estimate, so an offset error is invisible to the server. Under jitter the server's reported median divergence was 0.001 ms, while the real one was about 5 ms. Our measurements avoid this because all processes share one clock. *Future work:* evaluate on separate machines with an external time reference.
- **No security.** Packets are not authenticated, and the server accepts a new address for a known ClientID. An attacker could forge commands or replace a client. *Future work:* a session key and a message authentication code in each packet.
- **No recovery from a server restart.** A client that receives `ERROR` code 2 in READY logs it but does not send INIT again. Because these replies count as server activity, the 15 s silence timer does not stop the client either. *Future work:* return to INIT_SENT on code 2.
- **Fixed group and sequential commands.** The client list is fixed when the first command starts. A client that fails later adds a 1.5 s wait to every command. Commands run one at a time, and `ABORT` is defined but does not cancel a buffered command yet.
- **The filter is not optimal for uniform jitter.** We replayed the recorded jitter samples offline. A plain average of all 16 samples would have given a median divergence of 4.4 ms instead of 5.4 ms, while NTP's rule (the best 1 of 8) would have given 11.0 ms. Preferring low-RTT samples should help more when delays have occasional large spikes, which we did not test. *Future work:* choose the number of averaged samples from the measured jitter.
- **Limited loss model.** `loss 5% 10%` gives only weakly correlated loss. We measured 1.4% actual loss (91 of 6,371 packets, shutdown messages excluded), so long bursts were not tested. *Future work:* use netem's Gilbert-Elliott model (`loss gemodel`) and its `seed` option.
- **Processor cost and scale.** The busy-wait uses one CPU core for about 3 ms per command (20 ms on Windows). One unicast copy per client is simple, but multicast would suit large groups better.

## 9. References

1. J. Postel, "User Datagram Protocol", RFC 768, 1980. <https://www.rfc-editor.org/rfc/rfc768>
2. D. Mills et al., "Network Time Protocol Version 4: Protocol and Algorithms Specification", RFC 5905, 2010. <https://www.rfc-editor.org/rfc/rfc5905>
3. IEEE Std 1588-2019, "IEEE Standard for a Precision Clock Synchronization Protocol for Networked Measurement and Control Systems", 2020.
4. A. Stanford-Clark and H. L. Truong, "MQTT For Sensor Networks (MQTT-SN) Protocol Specification, Version 1.2", IBM, 2013. <https://mqtt.org/mqtt-specification/>
5. Z. Shelby, K. Hartke and C. Bormann, "The Constrained Application Protocol (CoAP)", RFC 7252, 2014. <https://www.rfc-editor.org/rfc/rfc7252>
6. V. Paxson et al., "Computing TCP's Retransmission Timer", RFC 6298, 2011. <https://www.rfc-editor.org/rfc/rfc6298>
7. F. Cristian, "Probabilistic clock synchronization", *Distributed Computing* 3, pp. 146-158, 1989. <https://doi.org/10.1007/BF01784024>
8. "tc-netem(8)", Linux manual page. <https://man7.org/linux/man-pages/man8/tc-netem.8.html>
9. Python Software Foundation, Python 3 standard library: `socket`, `struct`, `time`. <https://docs.python.org/3/library/>

## Appendix A: pcap Excerpts

The Wireshark display filter `udp.port == 9999` shows all CDDAP packets. `tcpdump -x -r <file> 'udp[8] = 0x14'` prints only the EXECUTE_AT packets. tcpdump records packets on `lo` after netem, so a packet that netem drops appears in the sender's CSV log but not in the pcap.

**A.1 Command 1 of the walkthrough** (`delay50_run1.pcap`, client 1, UDP payload only):

```
1797631997.317394  server > client  26 bytes
  14 00 0000 00000001 01 08 000662efd0a24d5a | 000662efd0a85086
  EXECUTE_AT, seq 1, BREACH, sent at ...7267290 us, target = 1797631997661318 us

1797631997.711649  client > server  42 bytes
  15 00 0001 00000001 01 18 000662efd0a850d2 | 000662efd0a85087 000662efd0a85086 ffff...
  ACTION_CONFIRM, client 1, executed at target + 1 us, target echo, negative offset (-10 us)
```

**A.2 Recovery of a lost command** (`burstloss_run1.pcap`, client 3, command 14; times in ms after the first copy):

| t (ms) | Packet | In pcap? | Explanation |
|---|---|---|---|
| 0.00 | EXECUTE_AT, Flags = 0 | no | Logged by the server at 1797632519.329080 s, then dropped by netem |
| 55.72 | EXECUTE_AT, Flags = 1 (RETRANSMIT) | yes | No ACK within the 50 ms RTO; the server checks its timers every 5 ms |
| 55.98 | ACK, client 3 | yes | Command received 550 ms before the deadline |
| 606.02 | target time | | All 4 clients executed; client 3 was 0.018 ms early |
| 606.70 | ACTION_CONFIRM, client 3 | yes | Confirmed and acknowledged at 606.78 ms |

```
1797632519.384739  server > client  26 bytes
  14 01 0000 0000000e 01 08 000662efefc12e5c | 000662efefc9947c
     ^^ RETRANSMIT flag; same SeqNum (14) and same target as the lost copy
```

**A.3 Late command** (same run, client 1, command 10). The test copy arrived 22.0 ms after the deadline. The client logged `MISSED_LATE`, did not execute, and sent `ACTION_CONFIRM` with Flags = 2 (MISSED).
