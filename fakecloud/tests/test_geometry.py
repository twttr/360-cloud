import pytest
from robot_maps import square

from fakecloud import geometry


def area(ring):
    return abs(geometry.signed_double_area(ring)) // 2


def test_split_keeps_the_area():
    pieces = geometry.split_polygon(square(0, 0), [250, -10, 250, 1010])
    assert sorted(area(piece) for piece in pieces) == [250_000, 750_000]


def test_merging_the_pieces_restores_the_room():
    first, second = geometry.split_polygon(square(0, 0), [0, 0, 1000, 1000])
    merged = geometry.merge_polygons(first, second)
    assert area(merged) == 1_000_000
    assert sorted(merged) == sorted(square(0, 0))


def test_merging_an_l_shape():
    merged = geometry.merge_polygons(square(0, 0), [[1000, 0], [1500, 0], [1500, 500], [1000, 500]])
    assert area(merged) == 1_250_000


@pytest.mark.parametrize("line", [[5000, 0, 5000, 10], [0, 0, 0, 0], [0, 0, 1000, 0]])
def test_a_line_that_does_not_cut_the_room_is_rejected(line):
    with pytest.raises(ValueError):
        geometry.split_polygon(square(0, 0), line)


def test_rooms_that_only_share_a_corner_or_nothing_cannot_be_merged():
    for other in (square(1000, 1000), square(3000, 0)):
        with pytest.raises(ValueError):
            geometry.merge_polygons(square(0, 0), other)


def test_a_crossing_outline_is_rejected():
    with pytest.raises(ValueError):
        geometry.split_polygon([[0, 0], [1000, 1000], [1000, 0], [0, 1000]], [500, -10, 500, 1010])
