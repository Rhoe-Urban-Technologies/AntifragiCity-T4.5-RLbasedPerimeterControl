"""Suggest a perimeter (Region A) for a network, from the package's own data only (any city, no past simulation).

Perimeter control protects a busy core by metering what enters it at the traffic lights on its boundary. So a good Region
A (1) carries a lot of the demand for its size and (2) has a boundary whose crossings are, as far as possible, at lights
ATC can control. The demand is the package's routed demand (built in SUMA's Simulate panel): every vehicle's route counts
once on each road it uses, per lane; without demand the suggestion uses the network alone (where the lights are).

The network is cut into square cells (a few hundred). From the busiest cells (else the ones with most lights) a region
grows one neighbouring cell at a time, each time taking the cell that keeps the most boundary crossings at traffic lights,
leaning towards compact shapes and busy cells. Along the way the best region of each size (small, medium, large share of
the network's roads) is kept, scored by: share of signalised boundary crossings × log(1 + lights on the boundary) × how
busy it is against the whole network. The best ones are then checked with the full perimeter analysis (phase roles,
separated phases, one shared B-to-A budget), so every suggestion returned can be trained.
"""
from collections import Counter, defaultdict
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon, box, mapping
from shapely.ops import unary_union

from atc_api.network import Network
from atc_api.perimeter import analyze

CELL_TARGET = 450   # about this many cells over the network's extent
SIZES = {'small': (0.02, 0.08), 'medium': (0.08, 0.20), 'large': (0.20, 0.40)}   # share of the network's roads
SEEDS = 10
CANDIDATES_PER_SIZE = 6


def demand_load(route_files: list[Path], movements: dict | None = None) -> dict[str, float]:
    """Vehicles per road over the demand: every route counts once on each of its roads (a route distribution by its
    probabilities). Streams the files: a city's demand has a hundred thousand routes. `movements`: a dict to fill with
    vehicles per movement, (road, next road) -> count."""
    load: dict[str, float] = defaultdict(float)
    moves: dict = defaultdict(float)

    def count(edges, weight):
        for e in edges:
            load[e] += weight
        if movements is not None:
            for pair in zip(edges, edges[1:]):
                moves[pair] += weight

    for path in route_files:
        dist: list[tuple[float, list[str]]] | None = None
        for event, el in ET.iterparse(path, events=('start', 'end')):
            if event == 'start':
                if el.tag == 'routeDistribution':
                    dist = []
                continue
            if el.tag == 'route' and el.get('edges'):
                edges = el.get('edges').split()
                if dist is not None:
                    dist.append((float(el.get('probability', 1)), edges))
                else:
                    count(edges, 1)
            elif el.tag == 'routeDistribution' and dist is not None:
                total = sum(p for p, _ in dist) or 1
                for p, edges in dist:
                    count(edges, p / total)
                dist = None
            if el.tag in ('vehicle', 'routeDistribution', 'route') and dist is None:
                el.clear()
    if movements is not None:
        movements.update(moves)
    return dict(load)


def route_files_of(config: Path) -> list[Path]:
    """The route files a SUMO configuration loads."""
    element = ET.parse(config).getroot().find('input/route-files')
    value = element.get('value', '') if element is not None else ''   # (an element without children is falsy)
    return [(config.parent / p).resolve() for p in value.split(',') if p]


def suggest(net: Network, load: dict[str, float] | None = None, min_green: float = 5) -> list[dict]:
    """Up to one suggestion per size (small, medium, large), each a trainable Region A: its polygon (lon/lat), what the
    perimeter analysis finds for it, and why it was chosen."""
    edges = list(net.edges.values())
    if len(edges) < 20:
        return []
    mids = {e.id: LineString(e.xy).interpolate(0.5, normalized=True) for e in edges}
    xs, ys = [p.x for p in mids.values()], [p.y for p in mids.values()]
    x0, y0 = min(xs), min(ys)
    size = min(800.0, max(120.0, math.sqrt(max((max(xs) - x0) * (max(ys) - y0), 1) / CELL_TARGET)))
    cell_of = {eid: (int((p.x - x0) // size), int((p.y - y0) // size)) for eid, p in mids.items()}
    cells: dict[tuple, list] = defaultdict(list)
    for e in edges:
        cells[cell_of[e.id]].append(e)
    lane_m = {c: sum(e.lanes * e.length for e in es) for c, es in cells.items()}
    busy = {c: sum((load or {}).get(e.id, 0) * e.length for e in es) for c, es in cells.items()}
    lights_in = Counter()
    for light in net.lights.values():
        if light.xy:
            lights_in[(int((light.xy[0] - x0) // size), int((light.xy[1] - y0) // size))] += 1
    has_load = bool(load) and sum(busy.values()) > 0
    per_lane = {c: busy[c] / lane_m[c] if lane_m[c] else 0 for c in cells}
    top = max(per_lane.values()) if has_load else 0

    movements = [(cell_of[a], cell_of[b], tl) for (a, b), tl in net.movements.items() if a in cell_of and b in cell_of]
    by_cell: dict[tuple, list[int]] = defaultdict(list)
    for i, (ca, cb, _) in enumerate(movements):
        by_cell[ca].append(i)
        if cb != ca:
            by_cell[cb].append(i)

    def neighbours(c):
        return [(c[0] + dx, c[1] + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)) if (c[0] + dx, c[1] + dy) in cells]

    n_edges, all_busy, all_lane = len(edges), sum(busy.values()), sum(lane_m.values())

    def grow(seed):
        """Grow from `seed`; for every size the best region seen, with its score."""
        region, roads, inside_busy, inside_lane = {seed}, len(cells[seed]), busy[seed], lane_m[seed]
        crossing = {i for i in by_cell[seed] if (movements[i][0] in region) != (movements[i][1] in region)}
        best: dict[str, tuple[float, frozenset]] = {}
        frontier = set(neighbours(seed))
        while frontier and roads <= SIZES['large'][1] * n_edges:
            choice = None
            for c in frontier:
                after = set(crossing)
                for i in by_cell[c]:
                    ca, cb, _ = movements[i]
                    if ((ca in region) or ca == c) != ((cb in region) or cb == c):
                        after.add(i)
                    else:
                        after.discard(i)
                signalised = sum(1 for i in after if movements[i][2])
                share = signalised / len(after) if after else 0
                compact = sum(nb in region for nb in neighbours(c)) / 4
                score = share + 0.15 * compact + (0.2 * per_lane[c] / top if has_load and top else 0.05 * min(lights_in[c], 4))
                if choice is None or score > choice[0]:
                    choice = (score, c, after)
            _, c, crossing = choice
            region.add(c)
            frontier |= set(neighbours(c))
            frontier -= region
            roads += len(cells[c])
            inside_busy += busy[c]
            inside_lane += lane_m[c]
            lights = {movements[i][2] for i in crossing if movements[i][2]}
            share = sum(1 for i in crossing if movements[i][2]) / len(crossing) if crossing else 0
            density = (inside_busy / inside_lane) / (all_busy / all_lane) if has_load and inside_lane and all_busy else 1.0
            score = share * math.log1p(len(lights)) * (0.5 + 0.5 * min(density, 2.0))
            for name, (lo, hi) in SIZES.items():
                if lo * n_edges <= roads <= hi * n_edges and score > best.get(name, (-1,))[0]:
                    best[name] = (score, frozenset(region), density)
        return best

    weight = {c: (per_lane[c] if has_load else lights_in[c] + 0.25 * sum(lights_in[n] for n in neighbours(c))) for c in cells}
    seeds: list[tuple] = []
    for c in sorted(cells, key=lambda c: weight[c], reverse=True):
        if all(abs(c[0] - s[0]) + abs(c[1] - s[1]) > 2 for s in seeds):
            seeds.append(c)
        if len(seeds) == SEEDS:
            break
    ranked: dict[str, list] = defaultdict(list)
    for seed in seeds:
        for name, found in grow(seed).items():
            ranked[name].append(found)

    def polygon_of(region) -> Polygon:
        shape = unary_union([box(x0 + cx * size, y0 + cy * size, x0 + (cx + 1) * size, y0 + (cy + 1) * size) for cx, cy in region])
        shape = max(shape.geoms, key=lambda g: g.area) if shape.geom_type == 'MultiPolygon' else shape
        shape = Polygon(shape.exterior)   # no holes: a hole holds no roads of the region anyway

        return shapely.transform(shape, lambda xy: np.array(net.to_lonlat([tuple(p) for p in xy])))

    out = []
    for name in SIZES:
        tried: list[frozenset] = []
        for score, region, density in sorted(ranked.get(name, []), key=lambda r: r[0], reverse=True)[:CANDIDATES_PER_SIZE]:
            if any(len(region & t) / len(region | t) > 0.8 for t in tried):
                continue
            tried.append(region)
            shape = polygon_of(region)
            a = analyze(net, net.edges_within(shape), {}, min_green)
            if not a.valid:
                continue
            crossings = sum(a.crossings.values())
            out.append({
                'size': name,
                'polygon': mapping(shape),
                'region_edge_count': a.region_edge_count,
                'region_length_km': a.region_length_km,
                'lights': sum(1 for l in a.lights if l.included),
                'lights_on_boundary': len(a.lights),
                'crossings': a.crossings,
                'controlled_share': round(a.crossings['controlled'] / crossings, 3) if crossings else 0,
                'action_bounds': a.action_bounds,
                'demand_density': round(density, 2) if has_load else None,
                'score': round(score, 4),
            })
            break
    return out
