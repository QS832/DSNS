# Status

*Last updated: 28 Dec 2026. Keep this file current: remove what is fixed, and date what you add.*

**Phase:** 1, Yanev replication. The reruns are done, the base setup is chosen. No PKI code exists yet.

**Dates:** supervisor meeting 15 Jan 2027, checkpoint presentation 28 Jan 2027.

**Earlier tables** are in the claude.ai project note "Yanev replication notes". None of them can be compared with new tables: on 28 Dec 2026 the path search, the knowledge rule, the routing of stuck messages and the orbital start changed. Tables with random failures from before that day are not valid at all: the failures were not spread over time.

Problems keep their number when others are removed. Check whether a problem still exists before fixing it.

## Base setup (decided by Luis, 28 Dec 2026)

**3 stripes, side links in a fixed grid, 4 border satellites per border, `segment` mode, planned updates + replacement** (checked every 10 s, replaced after 5 s cut off). K-medoids runs next to it with the same settings, for comparison only. It is `BASE` in `05_yanev.py`, and every experiment uses it unless an option says otherwise.

- **With the grid, planned updates never change anything**, because the links never move. Only replacement does.
- **Three stripes always all touch each other**, so results for k = 3 do not show what happens when a message has to cross a zone in between.
- **Base results** go in `thesis/results/`. None exist yet:

```bash
.venv/bin/python thesis/05_yanev.py schemes --seeds 5 --jobs 5 --save
.venv/bin/python thesis/05_yanev.py attack  --seeds 5 --jobs 5 --save
```

**Initial testing:** `thesis/results/initial_testing/` has the 7 runs of 28 Dec 2026 (commit aefcd7e) that led to this choice. They are valid for the settings in their first line, but check those before comparing: `schemes` and `segments` never replaced border satellites there, and the defaults were nearest side links and b = 1. The `attack` rows "b=4, planned + replaced" of 19:02 do have the base setup.

## Blocks the results

Nothing in the code any more: problems 1 to 7 were fixed on 28 Dec 2026, and `attack` and `schemes` were rerun with 5 seeds, with and without the grid.

## How results are made now (28 Dec 2026)

- **Replicates:** every seed has its own orbital start, zones, traffic, failures and losses. `--start 0` gives the old start.
- **`attack` has three cases:** no updates, planned updates, planned + replaced. Only the last one runs by default, `--cases none planned replaced` gives all three. With the grid the first two are identical (measured). With nearest side links, "no updates" also measures border satellites that lose their link through movement.
- **`schemes` also compares stripes with k-medoids,** paired per seed. Before, it only compared with `global`.
- **One rule for knowledge:** when all border satellites of a segment are down, its satellites and stations only know their own broken links.
- **Nobody answers:** `--no-answer wait` follows the paper's rule for failed reroutes, `detour` is our addition. Report both in `attack`.
- **Paths include the sending time per hop,** so "best possible" RTT and global routing are the best without queues and losses.
- **Border satellites always plan with everything they know.** Before, one that got stuck once forgot the failures of others, and sent messages towards border satellites that were down.
- **Compare rows** with the share back in time (`--within`, limits are our assumption) or `RTT common`, never with `RTT ms`. `*` marks a paired difference whose 95% interval does not contain 0. With many comparisons per table some `*` are chance, so choose the main questions first.

## Blocks the PKI part

8. `SegmentRouting` raises `IndexError` when a satellite sends or receives (`station_homes`).
9. `ForwardingActor` only handles `Packet`, and treats any data other than "ping" as the pong, which closes the trip.
10. `run()` takes no extra actors or loggers, and stops when the last trip ends. A revocation that is still spreading would be cut off.
11. A new border satellite knows everything at once, so zone upkeep costs nothing yet.
12. `KMedoids.assign` throws its centres away. They are needed if authorities sit there.
13. LTP retries, elevation and constellation have no command-line option.

## Explained, no fix needed for the replication

14. **Neighbour routing loops** when two satellites each know a different broken link and send the message back and forth. The message does not carry the failures it met. Traced for one case.
15. **K-medoids, 2 border satellites per border, one of each attacked, not replaced: 20% lost.** Two causes, traced for seeds 0 to 2. The surviving border satellites have at most one working link into the other segment, and messages wait when it fails at random. And a routing bug, now fixed, sent stuck messages the wrong way. Loss during the attack for seeds 0, 1 and 2 went from 20, 6.2 and 3.3% to 9.5, 0 and 3.3% (measured 28 Dec 2026 on uncommitted code, 600 s, orbital start 0; the second set includes the other fixes of that day). With border satellites immune to random failures it was 0% for all three, before the fixes. Do not use the older 0% result.
16. **Stripes touch almost every other stripe** with nearest side links (60 of 66 pairs at k = 12, against 12 with the grid, at orbital start 0). RFC 9717 assumes links to neighbouring orbits.

## Small bugs

18. `IdealLinks` crashes if loss is added.
