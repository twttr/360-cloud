"""Splitting and merging room polygons, in exact integer millimetres."""

import itertools
from fractions import Fraction

from .validation import is_integer


def clean_ring(vertices):
    if not isinstance(vertices, list) or not 3 <= len(vertices) <= 512:
        raise ValueError("Room polygons must have between 3 and 512 vertices")
    ring = []
    for point in vertices:
        if (not isinstance(point, list) or len(point) != 2
                or any(not is_integer(value) or abs(value) > 10000000
                       for value in point)):
            raise ValueError("Room polygon coordinates must be integer millimetres")
        point = list(point)
        if not ring or ring[-1] != point:
            ring.append(point)
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()
    changed = True
    while changed and len(ring) >= 3:
        changed = False
        for index in range(len(ring)):
            previous = ring[index - 1]
            current = ring[index]
            following = ring[(index + 1) % len(ring)]
            if ((current[0] - previous[0]) * (following[1] - current[1])
                    == (current[1] - previous[1]) * (following[0] - current[0])):
                ring.pop(index)
                changed = True
                break
    if len(ring) < 3 or signed_double_area(ring) == 0:
        raise ValueError("Room polygon has no area")
    return ring


def signed_double_area(ring):
    return sum(a[0] * b[1] - b[0] * a[1]
               for a, b in zip(ring, ring[1:] + ring[:1], strict=True))


def point_on_segment(point, a, b):
    return ((point[0] - a[0]) * (b[1] - a[1]) == (point[1] - a[1]) * (b[0] - a[0])
            and min(a[0], b[0]) <= point[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= point[1] <= max(a[1], b[1]))


def segments_intersect(a, b, c, d):
    ab_c = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    ab_d = (b[0] - a[0]) * (d[1] - a[1]) - (b[1] - a[1]) * (d[0] - a[0])
    cd_a = (d[0] - c[0]) * (a[1] - c[1]) - (d[1] - c[1]) * (a[0] - c[0])
    cd_b = (d[0] - c[0]) * (b[1] - c[1]) - (d[1] - c[1]) * (b[0] - c[0])
    if ((ab_c > 0) != (ab_d > 0) and ab_c and ab_d
            and (cd_a > 0) != (cd_b > 0) and cd_a and cd_b):
        return True
    return ((ab_c == 0 and point_on_segment(c, a, b))
            or (ab_d == 0 and point_on_segment(d, a, b))
            or (cd_a == 0 and point_on_segment(a, c, d))
            or (cd_b == 0 and point_on_segment(b, c, d)))


def validate_simple_polygon(ring):
    count = len(ring)
    for first in range(count):
        a, b = ring[first], ring[(first + 1) % count]
        for second in range(first + 1, count):
            if second == first or second == (first + 1) % count or first == (second + 1) % count:
                continue
            c, d = ring[second], ring[(second + 1) % count]
            if segments_intersect(a, b, c, d):
                raise ValueError("Room polygon intersects itself")
    return ring


def clip_polygon(ring, start, end, side):
    direction = (end[0] - start[0], end[1] - start[1])

    def distance(point):
        return (direction[0] * (point[1] - start[1])
                - direction[1] * (point[0] - start[0])) * side

    output = []
    previous = ring[-1]
    previous_distance = distance(previous)
    for current in ring:
        current_distance = distance(current)
        previous_inside = previous_distance >= 0
        current_inside = current_distance >= 0
        if previous_inside != current_inside:
            fraction = Fraction(previous_distance, previous_distance - current_distance)
            output.append([
                round(Fraction(previous[0]) + fraction * (current[0] - previous[0])),
                round(Fraction(previous[1]) + fraction * (current[1] - previous[1])),
            ])
        if current_inside:
            output.append(list(current))
        previous, previous_distance = current, current_distance
    return output


def polygon_fragments(vertices):
    fragments = []
    pending = [vertices]
    while pending:
        ring = pending.pop()
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring.pop()
        simplified = []
        for point in ring:
            if not simplified or simplified[-1] != point:
                simplified.append(point)
        positions = {}
        repeated = None
        for index, point in enumerate(simplified):
            key = tuple(point)
            if key in positions:
                repeated = (positions[key], index)
                break
            positions[key] = index
        if repeated:
            first, second = repeated
            pending.extend((simplified[first:second], simplified[second:] + simplified[:first]))
            continue
        try:
            ring = validate_simple_polygon(clean_ring(simplified))
        except ValueError:
            continue
        fragments.append(ring)
    return fragments


def split_polygon(vertices, line):
    ring = validate_simple_polygon(clean_ring(vertices))
    if (not isinstance(line, list) or len(line) != 4
            or any(not is_integer(value) or abs(value) > 10000000
                   for value in line)):
        raise ValueError("Draw a cut line using integer millimetre coordinates")
    start, end = line[:2], line[2:]
    if start == end:
        raise ValueError("The cut line must have two different endpoints")
    fragments = polygon_fragments(clip_polygon(ring, start, end, 1))
    fragments += polygon_fragments(clip_polygon(ring, start, end, -1))
    if len(fragments) != 2:
        raise ValueError("The cut must divide the room into exactly two connected areas")
    if sum(abs(signed_double_area(fragment)) for fragment in fragments) != abs(signed_double_area(ring)):
        raise ValueError("The cut geometry is too small or imprecise; draw a different line")
    return fragments


def merge_polygons(first, second):
    rings = [validate_simple_polygon(clean_ring(vertices)) for vertices in (first, second)]
    rings = [ring if signed_double_area(ring) > 0 else list(reversed(ring)) for ring in rings]
    split_edges = []
    for source, other in ((rings[0], rings[1]), (rings[1], rings[0])):
        for index, a in enumerate(source):
            b = source[(index + 1) % len(source)]
            direction = (b[0] - a[0], b[1] - a[1])
            points = {tuple(a), tuple(b)}
            for other_index, c in enumerate(other):
                d = other[(other_index + 1) % len(other)]
                if direction[0] * (d[1] - c[1]) != direction[1] * (d[0] - c[0]):
                    continue
                if direction[0] * (c[1] - a[1]) != direction[1] * (c[0] - a[0]):
                    continue
                for point in (c, d):
                    if point_on_segment(point, a, b):
                        points.add(tuple(point))
            ordered = sorted(points, key=lambda point: Fraction(
                (point[0] - a[0]) * direction[0] + (point[1] - a[1]) * direction[1],
                direction[0] ** 2 + direction[1] ** 2))
            split_edges.extend(itertools.pairwise(ordered))
    counts = {}
    for edge in split_edges:
        counts[edge] = counts.get(edge, 0) + 1
    if any(count > 1 for count in counts.values()):
        raise ValueError("Rooms overlap and cannot be merged")
    exterior = []
    shared = 0
    for edge in split_edges:
        if (edge[1], edge[0]) in counts:
            if edge < (edge[1], edge[0]):
                shared += 1
            continue
        exterior.append(edge)
    if not shared:
        raise ValueError("Rooms must share a boundary to be merged")
    outgoing = {}
    for edge in exterior:
        outgoing.setdefault(edge[0], []).append(edge)
    if any(len(edges) != 1 for edges in outgoing.values()):
        raise ValueError("The merged room would have holes, fragments, or an ambiguous boundary")
    start = min(exterior)
    current = start
    used = set()
    ring = [list(start[0])]
    while current not in used:
        used.add(current)
        ring.append(list(current[1]))
        candidates = outgoing.get(current[1], [])
        if len(candidates) != 1:
            raise ValueError("The merged room has an incomplete boundary")
        current = candidates[0]
    if current != start or len(used) != len(exterior):
        raise ValueError("Rooms must form one connected area without holes")
    return validate_simple_polygon(clean_ring(ring))
