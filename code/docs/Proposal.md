# CDDAP — Project Proposal (Phase 1)

**Course:** CSE361 Computer Networking, Fall 2026\
**Protocol name / version:** CDDAP v1

**Team Members:**

1. Youssef Atef Ibrahim Abd-Elkadder Elnaggar — `23P0341`
2. Shrouk Gamil Aboud — `2201086`
3. Kirollos Elkess Antonious Louiz Hanna — `2300411`
4. Zeyad Magdy Mostafa Ibrahem — `18P4163`
5. Mohamed Ashraf Salah Metwally Abdallah — `23P0185`

## 1. Assigned scenario

Project 3 — *Synchronized Tactical Breach*. A master server commands at least four distributed clients to perform a simulated action at the same coordinated timestamp, over UDP only. Required: continuous RTT measurement, clock-offset calculation, deadline-aware packet expiration, and measurement of synchronization drift, execution variance and late-packet drop rate under `netem` delay, jitter and burst loss.

## 2. Motivation

Many real-time systems need several machines to act at the same instant: robot swarms, synchronized audio/video playback, distributed sensor sampling, multiplayer game events. The network cannot deliver a command to all nodes simultaneously, because each path has a different and varying delay, and each node's clock is slightly wrong. Instead of trying to deliver faster, CDDAP sends the command early with an absolute future execution time. Every client corrects for its own clock error and executes exactly at that time. This turns a network-delay problem into a clock-estimation problem, which is the core challenge of the project.

## 3. Proposed approach

* **Transport.** UDP only (no TCP control channel). Reliability is added only where needed (stop-and-wait retransmission for `INIT` and `DATA`).

* **Header.** Fixed 18-byte binary header: `version+type` (1 B), `flags` (1 B), `ClientID` (2 B), `SeqNum` (4 B), `Action_Command` (1 B), `PayloadLen` (1 B), 64-bit microsecond `Timestamp` (8 B). Payload is at most 255 bytes (limit: 256).

* **Clock synchronization.** NTP-style four-timestamp exchange. The client records $t_1$ (send), the server records $t_2$ (receive) and $t_3$ (send), and the client records $t_4$ (receive):

  * $\text{RTT} = (t_4 - t_1) - (t_3 - t_2)$
  * $\text{offset} = \frac{(t_2 - t_1) + (t_3 - t_4)}{2}$ (server clock minus client clock)

  In Phase 2 the client keeps a rolling window of samples, discards samples with large RTT, and uses a rolling average or median to resist jitter.

* **Deadline execution.** The server sends `EXECUTE_AT` with an absolute target time (`now + 300–1000 ms`). The client converts it to its local clock (`target - offset`), buffers it, and executes when its clock reaches that time. If the target is already in the past on arrival, the client drops the packet and logs a deadline miss. The client then sends `ACTION_CONFIRM` with its actual execution timestamp, and the server computes the divergence.

* **Original mechanisms (planned).**

  1. *Piggyback sampling:* every packet carries the sender's clock in the header, so any packet exchange can feed the offset estimator, not only dedicated `SYNC` messages.
  2. *Adaptive sync interval:* the server sends a sync-interval hint in `SYNC_RESP`. Phase 2 will shorten it when the measured RTT variance is high and lengthen it when the network is stable.