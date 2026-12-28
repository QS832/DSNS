"""Experiments based on Yanev et al., "Secure and Scalable Rerouting in LEO Satellite Networks",
with k-medoids and stripes side by side, and border satellites that can change over time.

Run from the repository root:

  .venv/bin/python thesis/05_yanev.py count       how many segments, borders and border satellites (no simulation)
  .venv/bin/python thesis/05_yanev.py links       what LTP adds to the RTT, compared with ideal links
  .venv/bin/python thesis/05_yanev.py schemes     compare the routing schemes with 0, 15 and 30% of links down
  .venv/bin/python thesis/05_yanev.py segments    try other numbers of segments and of border satellites
  .venv/bin/python thesis/05_yanev.py borders     border satellites that stay the same, against ones that are updated
  .venv/bin/python thesis/05_yanev.py attack      take out border satellites: no updates, planned updates, replacement
  .venv/bin/python thesis/05_yanev.py trace       follow one message hop by hop

Segments: --segmenting kmedoids stripes   how to group the satellites (default: both. trace: kmedoids)
          --segments 3    how many segments (k)
          --borders 1     how many border satellites on each border between two segments (b)
          --mode segment segment-direct   always go via border satellites, or only ask them after a problem
          --update 10     check every so many seconds whether border satellites still link both segments. 0 = never
          --replace 5     attack: replace a border satellite after it has been cut off for so many seconds
          --no-answer wait  satellite at a broken link, and no border satellite answers: wait, or detour around it
          count and segments take several values for --segments and --borders, attack for --borders.
          schemes and attack take both values for --no-answer: wait detour. That doubles the segment routing runs.

Options: --seconds 600   simulated time      --rate 0.5   pings per second
         --seed 0        traffic, failures   --paths hops  OSPF-like paths (fewest hops) instead of lowest latency
         --links ltp     ltp or ideal        --mbit 100    link speed
         --size 10000    bytes per message   --loss 0.01   chance that a segment gets lost on a link
         --sides grid    side links to the neighbouring orbit, always the same, instead of the nearest satellite
         --seeds 5       repeat with seeds 0, 1, .. 4 (counting from --seed): mean ± 95% confidence interval
         --save          also write everything to a new file in thesis/results/, when the run has finished
         --within 200 500 2000   columns with the share of all trips that were back within so many ms
         --jobs 5        run so many seeds at the same time, each on its own processor core. Same results, only faster
         --start 0       where the orbits are at the beginning, in seconds (default: every seed has its own)
         --immune        the first border satellites never fail at random, as in the paper

The parts live in thesis/leo/:
  network.py   satellites, ground stations, links     failures.py  what breaks and when
  segments.py  k-medoids, stripes, border satellites  routing.py   the four schemes: who knows what
  paths.py     the shortest-path algorithm            simulate.py  sending messages and measuring RTT
  links.py     getting a message over one link: LTP or ideal
  record.py    which command and which version of the code made a result
"""
import argparse
import io
import multiprocessing
import os
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import nullcontext, redirect_stdout
from functools import partial

import numpy as np

from dsns.constellation import WalkerISLHelper

from leo.failures import RandomLinks, SatellitesDown, Together
from leo.links import IdealLinks, LtpLinks
from leo.network import EARTH_TURN, LeoNetwork, NearestSideLinks
from leo.paths import PathFinder
from leo.record import Record, saved
from leo.routing import GlobalRouting, NeighbourRouting, SegmentRouting, SourceRouting
from leo.segments import KMedoids, SegmentMap, Stripes
from leo.simulate import MIN_SEEDS, WITHIN, Table, make_traffic, print_differences, print_table, run

CITIES = {  # name: (latitude, longitude)
    "Delft": (52.0, 4.4), "New York": (40.7, -74.0), "Los Angeles": (34.0, -118.2), "Sao Paulo": (-23.5, -46.6),
    "Santiago": (-33.4, -70.7), "Cape Town": (-33.9, 18.4), "Nairobi": (-1.3, 36.8), "Mumbai": (19.1, 72.9),
    "Tokyo": (35.7, 139.7), "Sydney": (-33.9, 151.2),
}
ORBITS, PER_ORBIT = 72, 22  # same size as script 04
SEGMENTERS = {"kmedoids": KMedoids, "stripes": Stripes}  # add your own segmenter here


def starlink_like(sides="nearest", start_time=0.0):
    if sides == "grid":  # slot offset 2, as in DSNS's own Starlink preset
        side_links = WalkerISLHelper(ORBITS, PER_ORBIT, intra_layer_links=False, inter_layer_links=2)
    else:
        side_links = NearestSideLinks(per_orbit=PER_ORBIT, max_km=1500)
    return LeoNetwork(orbits=ORBITS, per_orbit=PER_ORBIT, altitude_km=550, inclination=53, ground=CITIES,
                      side_links=side_links, phase_offset=65 / 72 * 360, start_time=start_time)


def orbital_start(args, seed):
    """Every seed starts at its own moment of one day, so that it also gets its own positions, links and segments."""
    if args.start is not None:
        return args.start
    return int(np.random.default_rng([seed, 1]).integers(EARTH_TURN))  # [seed, 1]: independent of traffic and failures


class Experiment:
    """Everything for one seed."""

    def __init__(self, args, seed, first=True):
        self.args, self.seed, self.first = args, seed, first
        self.paths = PathFinder(args.paths)
        self.start_time = orbital_start(args, seed)
        self.start = starlink_like(args.sides, self.start_time)  # the network at t = 0, used to make the segments
        self.traffic = make_traffic(self.start, args.seconds, args.rate, seed)
        self.splits = {}

    def say(self, text):
        """The explanation above the tables, once for all seeds."""
        if self.first:
            print(text, flush=True)

    # ---- segments
    def split(self, kind, k, b):
        """The segmenter, and the segments and border satellites it gives at t = 0."""
        if (kind, k, b) not in self.splits:
            segmenter = SEGMENTERS[kind](k, b)
            self.splits[kind, k, b] = segmenter, segmenter.split(self.start)
        return self.splits[kind, k, b]

    def segment_router(self, kind, k, b, mode, update=None, replace=0, no_answer=None):
        """A new router with its own segment map, for one run."""
        no_answer = no_answer or self.one(self.args.no_answer, "--no-answer")
        segmenter, start = self.split(kind, k, b)
        update = self.args.update if update is None else update
        return SegmentRouting(self.paths, SegmentMap(segmenter, start, update, replace), direct=mode == "segment-direct",
                              no_answer=no_answer)

    # ---- running
    def random_failures(self, share, splits):
        """The same failures for every row of a table. splits: the (kind, k, b) that appear in it."""
        immune = set().union(*(self.split(*s)[1].border_sats for s in splits)) if self.args.immune else set()
        return RandomLinks(share, immune=immune, seed=self.seed)

    def link_layer(self):
        if self.args.links == "ideal":
            return IdealLinks()
        return LtpLinks(self.args.mbit, self.args.loss, seed=self.seed)

    def trips(self, router, failures=None, link_layer=None):
        """Every run gets a fresh network and link layer, but the same links, traffic and failures."""
        net = starlink_like(self.args.sides, self.start_time)
        net.failures = failures
        net.segment_map = getattr(router, "map", None)
        return run(net, router, self.traffic, PathFinder("latency"), link_layer or self.link_layer(), self.args.size)

    # ---- choices from the command line, or else the experiment's own values
    def ks(self, *default):
        return self.args.segments or list(default)

    def bs(self, *default):
        return self.args.borders or list(default)

    def rules(self):
        """{what to do when no border satellite answers: how to show that in a row label}"""
        rules = self.args.no_answer
        return {rule: f", {rule}" if len(rules) > 1 else "" for rule in rules}

    def one(self, values, option):
        if len(values) > 1:
            raise SystemExit(f"{self.args.experiment} takes one value for {option}")
        return values[0]


def show_segments(kind, segments):
    sizes = ", ".join(str(len(segments.inside[s])) for s in sorted(segments.inside))
    print(f"  {kind}: {len(segments.inside)} segments of {sizes} satellites")
    if len(segments.borders) <= 6:
        for pair, sats in segments.borders.items():
            print(f"    border {pair}: satellites {', '.join(map(str, sats))}")
    else:
        print(f"    {len(segments.borders)} borders, {len(segments.border_sats)} border satellites")


def describe_updates(args):
    return f"checked every {args.update} s" if args.update else "never updated"


# ---------------------------------------------------------------- the experiments
def count(ex):
    print(f"COUNT: {ex.start.n_sats} satellites at t = 0. Two segments share a border if a link connects them.")
    print(f"\n  {'segmenting':>10} {'segments (k)':>13} {'per border (b)':>15} {'borders':>8} {'border sats':>12} "
          f"{'share':>7}   segment sizes")
    for kind in ex.args.segmenting:
        for k in ex.ks(2, 3, 4, 6, 8, 12):
            for b in ex.bs(1, 2, 3):
                s = ex.split(kind, k, b)[1]
                sizes = sorted((len(sats) for sats in s.inside.values()), reverse=True)
                sizes = ", ".join(map(str, sizes)) if k <= 6 else f"{sizes[-1]} to {sizes[0]}"
                print(f"  {kind:>10} {k:>13} {b:>15} {len(s.borders):>8} {len(s.border_sats):>12} "
                      f"{len(s.border_sats) / ex.start.n_sats:>7.1%}   {sizes}")


def links(ex):
    a = ex.args
    ex.say(f"LINKS: no failures, global routing, messages of {a.size} bytes over {a.mbit:.0f} Mbit/s links")
    table = Table("link layer")
    table.add("ideal", ex.trips(GlobalRouting(ex.paths), link_layer=IdealLinks()))
    for loss in (0.0, 0.01, 0.05):
        table.add(f"LTP, {loss:.0%} of segments lost",
                  ex.trips(GlobalRouting(ex.paths), link_layer=LtpLinks(a.mbit, loss, seed=ex.seed)))
    table.add("LTP, 1% lost, deep-space timer",
              ex.trips(GlobalRouting(ex.paths), link_layer=LtpLinks(a.mbit, 0.01, margin=2.0, seed=ex.seed)))
    for label, _, _ in table.rows[1:]:
        table.compare(label, "ideal")
    return [table]


def schemes(ex):
    ex.say("SCHEMES: the same traffic and the same random link failures (60 s each) for everybody")
    ex.say(f"  border satellites are {describe_updates(ex.args)}")
    k, b = ex.one(ex.ks(3), "--segments"), ex.one(ex.bs(1), "--borders")
    splits = [(kind, k, b) for kind in ex.args.segmenting]
    if ex.first:
        for kind, _, _ in splits:
            show_segments(kind, ex.split(kind, k, b)[1])
    tables = []
    for share in (0.0, 0.15, 0.30):
        table = Table(f"{share:.0%} of links down")
        for router in (SourceRouting(ex.paths), NeighbourRouting(ex.paths)):
            table.add(router.name, ex.trips(router, ex.random_failures(share, splits)))
        for mode in ex.args.mode or ["segment", "segment-direct"]:
            for kind in ex.args.segmenting:
                for rule, shown in ex.rules().items():
                    router = ex.segment_router(kind, k, b, mode, no_answer=rule)
                    trips = ex.trips(router, ex.random_failures(share, splits))
                    table.add(f"{mode}, {kind}{shown}", trips, router.map.new_borders())
        table.add("global", ex.trips(GlobalRouting(ex.paths), ex.random_failures(share, splits)))
        for label, _, _ in table.rows[:-1]:
            table.compare(label, "global")
        if len(ex.rules()) > 1:
            for mode in ex.args.mode or ["segment", "segment-direct"]:
                for kind in ex.args.segmenting:
                    table.compare(f"{mode}, {kind}, detour", f"{mode}, {kind}, wait")
        tables.append(table)
    return tables


def compare_kinds(ex):
    return {"kmedoids", "stripes"} <= set(ex.args.segmenting)


def segment_numbers(ex):
    ex.say("SEGMENTS: 15% of links down, other numbers of segments (k) and border satellites per border (b)")
    ex.say(f"  border satellites are {describe_updates(ex.args)}")
    splits = [(kind, k, b) for kind in ex.args.segmenting for k in ex.ks(3, 6, 12) for b in ex.bs(1, 3)]
    tables = []
    for mode in ex.args.mode or ["segment"]:
        table = Table(mode)
        for kind, k, b in splits:
            router = ex.segment_router(kind, k, b, mode)
            trips = ex.trips(router, ex.random_failures(0.15, splits))
            table.add(f"{kind}, k={k}, b={b}", trips, router.map.new_borders())
        if compare_kinds(ex):
            for k in ex.ks(3, 6, 12):
                for b in ex.bs(1, 3):
                    table.compare(f"stripes, k={k}, b={b}", f"kmedoids, k={k}, b={b}")
        tables.append(table)
    return tables


def split_by_time(tables, label, trips, segment_map):
    """Add one run to several tables, each about the trips sent in one part of it. tables: {(begin, end): Table}"""
    for (begin, end), table in tables.items():
        table.add(label, [t for t in trips if begin <= t.sent < end], segment_map.new_borders(begin, end))


def moving_borders(ex):
    update, seconds = ex.args.update or 10, ex.args.seconds
    ex.say(f"BORDERS: 15% of links down. Border satellites chosen once, against checked every {update} s")
    ex.say("  Each run is shown in three parts, to see whether fixed border satellites get worse with time")
    k, b = ex.one(ex.ks(3), "--segments"), ex.one(ex.bs(1), "--borders")
    splits = [(kind, k, b) for kind in ex.args.segmenting]
    parts = [(part * seconds / 3, (part + 1) * seconds / 3) for part in range(3)]
    result = []
    for mode in ex.args.mode or ["segment"]:
        tables = {(begin, end): Table(f"{mode}, {begin:.0f} to {end:.0f} s") for begin, end in parts}
        for kind, _, _ in splits:
            for label, every in (("fixed", 0), ("updated", update)):
                router = ex.segment_router(kind, k, b, mode, update=every)
                trips = ex.trips(router, ex.random_failures(0.15, splits))
                split_by_time(tables, f"{kind}, {label}", trips, router.map)
            for table in tables.values():
                table.compare(f"{kind}, updated", f"{kind}, fixed")
        result += tables.values()
    return result


def border_victims(segment_map, target):
    now = segment_map.current
    return now.primary() if target == "one per border" else now.border_sats


def attack(ex):
    seconds, update, replace = ex.args.seconds, ex.args.update or 10, ex.args.replace
    begin, end = seconds / 3, 2 * seconds / 3
    cases = {"no updates": (0, 0), "planned updates": (update, 0), "planned + replaced": (update, replace)}
    ex.say(f"ATTACK: border satellites are down from {begin:.0f} to {end:.0f} s, on top of 15% random failures")
    ex.say("  no updates          the border satellites of t = 0 stay, whatever happens")
    ex.say(f"  planned updates     every {update} s, replace those without a link into the other segment. This does not look")
    ex.say("                      at failures, but can still happen to replace one that is under attack")
    ex.say(f"  planned + replaced  also replace those that have been cut off for {replace} s")
    ex.say("  The attacker hits the border satellites of the moment the attack begins, not their replacements")
    k = ex.one(ex.ks(3), "--segments")
    splits = [(kind, k, b) for kind in ex.args.segmenting for b in ex.bs(1, 2)]
    runs = [(kind, b, rule, shown) for kind, _, b in splits for rule, shown in ex.rules().items()]
    parts = {"before": (0, begin), "during": (begin, end), "after": (end, seconds)}
    result = []
    for mode in ex.args.mode or ["segment"]:
        done = {}  # with 1 per border, "one per border" and "all" are the same run
        for target in ("one per border", "all"):
            tables = {times: Table(f"{mode}, hit: {target}, {part} the attack") for part, times in parts.items()}
            for kind, b, rule, shown in runs:
                for case, (every, after) in cases.items():
                    key = kind, b, rule, case, target if b > 1 else "all"
                    if key not in done:
                        router = ex.segment_router(kind, k, b, mode, update=every, replace=after, no_answer=rule)
                        # Called when the attack begins, so that it hits the border satellites of that moment
                        victims = partial(border_victims, router.map, target)
                        failures = Together(ex.random_failures(0.15, splits), SatellitesDown(victims, begin, end - begin))
                        done[key] = ex.trips(router, failures), router.map
                    split_by_time(tables, f"{kind}, b={b}, {case}{shown}", *done[key])
            for table in tables.values():
                for kind, b, _, shown in runs:
                    for case in list(cases)[1:]:
                        table.compare(f"{kind}, b={b}, {case}{shown}", f"{kind}, b={b}, no updates{shown}")
                if compare_kinds(ex):
                    for b in ex.bs(1, 2):
                        for shown in ex.rules().values():
                            for case in cases:
                                table.compare(f"stripes, b={b}, {case}{shown}", f"kmedoids, b={b}, {case}{shown}")
                if len(ex.rules()) > 1:
                    for kind, _, b in splits:
                        for case in cases:
                            table.compare(f"{kind}, b={b}, {case}, detour", f"{kind}, b={b}, {case}, wait")
            result += tables.values()
    return result


def trace(ex):
    """One trip that needed a new route, as seen by segment-direct routing with 30% of the links down."""
    kind = ex.one(ex.args.segmenting, "--segmenting")
    k, b = ex.one(ex.ks(3), "--segments"), ex.one(ex.bs(1), "--borders")
    router = ex.segment_router(kind, k, b, "segment-direct")
    trips = ex.trips(router, ex.random_failures(0.30, [(kind, k, b)]))
    trip = next((t for t in trips if t.rtt and t.requests and not t.stored and all(r[4] for r in t.requests)), None)
    if trip is None:
        raise SystemExit("No trip needed a new route in this run. Try another --seed.")
    name, member = ex.start.name, router.segments.member
    print(f"TRACE, {kind}: {name(trip.source)} -> {name(trip.destination)} and back, sent at {trip.sent:.1f} s")
    questions = {(round(time, 9), node): (border, delay) for time, node, border, delay, _ in trip.requests}
    for time, node, message in trip.log:
        where = name(node) if ex.start.is_station(node) else f"{node} (segment {member[node]})"
        note = ""
        if (round(time, 9), node) in questions:
            border, delay = questions[round(time, 9), node]
            note = f"  problem ahead: asks border satellite {border}, new route after {delay * 1e3:.1f} ms"
        elif node in router.map.ever:
            note = "  border satellite (at some point in this run)"
        print(f"  {(time - trip.sent) * 1e3:7.1f} ms  {message}  {where}{note}")
    print(f"  RTT {trip.rtt * 1e3:.1f} ms, best possible {trip.ideal * 1e3:.1f} ms, "
          f"of which {sum(r[3] for r in trip.requests) * 1e3:.1f} ms spent asking")


EXPERIMENTS = {"count": count, "links": links, "schemes": schemes, "segments": segment_numbers,
               "borders": moving_borders, "attack": attack, "trace": trace}


def run_seed(args, i):
    """The i-th seed: (title, pairs, numbers) of every table. The trips themselves are not needed any more."""
    tables = EXPERIMENTS[args.experiment](Experiment(args, args.seed + i, first=i == 0))
    return [(table.title, table.pairs, table.summaries(args.within)) for table in tables or []]


def run_seed_apart(args, i):
    """The same in a process of its own. What it prints goes back as text, or --save would miss it."""
    text = io.StringIO()
    with redirect_stdout(text):
        tables = run_seed(args, i)
    return text.getvalue(), tables


def side_by_side(args):
    """All seeds, args.jobs at a time. If one of them fails, the others are stopped."""
    sys.stdout.flush()  # or every process would print what is still waiting here once more
    # "fork" copies this process, with the code as it was loaded at the start: editing a file now changes nothing
    pool = ProcessPoolExecutor(min(args.jobs, args.seeds), mp_context=multiprocessing.get_context("fork"))
    try:
        waiting = {pool.submit(run_seed_apart, args, i): i for i in range(args.seeds)}
        results = {}
        for future in as_completed(waiting):
            i = waiting[future]
            results[i] = future.result()
            print(f"seed {args.seed + i} done ({len(results)} of {args.seeds})", file=sys.stderr, flush=True)
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        for process in multiprocessing.active_children():
            process.terminate()
        raise
    pool.shutdown()
    print("".join(results[i][0] for i in range(args.seeds)), end="")
    return [results[i][1] for i in range(args.seeds)]


def one_by_one(args):
    per_seed = []
    for i in range(args.seeds):
        if args.seeds > 1:
            print(f"seed {args.seed + i} ({i + 1} of {args.seeds}) ...", file=sys.stderr, flush=True)
        per_seed.append(run_seed(args, i))
    return per_seed


def repeat(args):
    """Run an experiment for every seed, and print its tables. count and trace print everything themselves."""
    seeds = range(args.seed, args.seed + args.seeds)
    print(f"  Seeds:    {', '.join(map(str, seeds))}   "
          f"(orbital start: {', '.join(str(orbital_start(args, seed)) for seed in seeds)} s)\n", flush=True)
    per_seed = side_by_side(args) if min(args.jobs, args.seeds) > 1 else one_by_one(args)
    print()
    if args.seeds > 1:
        print(f"  Mean ± 95% confidence interval over {args.seeds} seeds. Each seed has its own orbital start, segments, traffic,"
              " failures and losses")
    if args.experiment not in ("count", "trace"):
        print(f"  Differences are taken per seed. * = the interval does not contain 0 (only shown from {MIN_SEEDS} seeds)")
    for same_table in zip(*per_seed):
        title, pairs, _ = same_table[0]
        numbers = [numbers for _, _, numbers in same_table]
        print_table(title, numbers)
        print_differences(title, pairs, numbers, args.within)


def at_least(minimum):
    def check(text):
        if int(text) < minimum:
            raise argparse.ArgumentTypeError(f"must be {minimum} or more")
        return int(text)
    return check


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("experiment", choices=list(EXPERIMENTS))
    parser.add_argument("--segmenting", choices=list(SEGMENTERS), nargs="+")
    parser.add_argument("--segments", type=at_least(2), nargs="+", metavar="K")
    parser.add_argument("--borders", type=at_least(1), nargs="+", metavar="B")
    parser.add_argument("--mode", choices=["segment", "segment-direct"], nargs="+")
    parser.add_argument("--update", type=at_least(0), default=10)
    parser.add_argument("--replace", type=at_least(1), default=5)
    parser.add_argument("--no-answer", choices=["wait", "detour"], nargs="+", default=["wait"])
    parser.add_argument("--seconds", type=at_least(3))
    parser.add_argument("--rate", type=float, default=0.5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--seeds", type=at_least(1), default=1, metavar="N")
    parser.add_argument("--save", action="store_true")
    parser.add_argument("--within", type=at_least(1), nargs="+", default=WITHIN, metavar="MS")
    parser.add_argument("--jobs", type=at_least(1), default=1, metavar="N")
    parser.add_argument("--start", type=at_least(0), metavar="SECONDS")
    parser.add_argument("--paths", choices=["latency", "hops"], default="latency")
    parser.add_argument("--links", choices=["ltp", "ideal"], default="ltp")
    parser.add_argument("--mbit", type=float, default=100.0)
    parser.add_argument("--loss", type=float, default=0.01)
    parser.add_argument("--size", type=int, default=10_000)
    parser.add_argument("--sides", choices=["nearest", "grid"], default="nearest")
    parser.add_argument("--immune", action="store_true")
    args = parser.parse_args()
    args.seconds = args.seconds or {"borders": 1800, "trace": 60}.get(args.experiment, 600)
    args.segmenting = args.segmenting or (["kmedoids"] if args.experiment == "trace" else ["kmedoids", "stripes"])
    if args.seeds > 1 and args.experiment in ("count", "trace"):
        parser.error(f"{args.experiment} uses one seed: use --seed")
    if args.jobs > (os.cpu_count() or 1):
        parser.error(f"--jobs: this computer has {os.cpu_count()} processor cores")
    args.within = sorted(set(args.within))
    args.no_answer = list(dict.fromkeys(args.no_answer))
    limit = {"kmedoids": ORBITS * PER_ORBIT, "stripes": ORBITS}
    for kind in args.segmenting:
        if max(args.segments or [0]) > limit[kind]:
            parser.error(f"--segments: {kind} can make at most {limit[kind]} segments")
    if round(args.seconds * args.rate) < 1:
        parser.error("no traffic: --seconds times --rate must be at least 1 ping")
    record = Record()
    with saved(record.file(args.experiment)) if args.save else nullcontext():
        record.show()
        repeat(args)
