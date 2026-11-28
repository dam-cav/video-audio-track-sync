import imagehash

from common.twins import (
    add_manual_twins,
    find_twin_frames,
    longest_ordered_pairs,
)


def h(block):
    """Hash with 8 bits set in the given byte, 16 bits away from any other block."""
    return imagehash.hex_to_hash(f"{0xFF << (8 * block):016x}")


NOISE = imagehash.hex_to_hash("0f0f0f0f0f0f0f0f")


def frames(first_index, hashes):
    return [
        {"scene_frame_index": first_index + i, "hash": hash}
        for i, hash in enumerate(hashes)
    ]


def test_matches_each_frame_to_its_closest_twin():
    main = frames(0, [h(0), h(1), h(2)])
    brothers = frames(10, [h(0), NOISE, h(1), h(2)])

    pairs = find_twin_frames(main, brothers)

    assert [(p["main"], p["twin"], p["distance"]) for p in pairs] == [
        (0, 10, 0),
        (1, 12, 0),
        (2, 13, 0),
    ]


def test_reverse_swaps_main_and_twin():
    main = frames(10, [h(0), h(1)])
    brothers = frames(0, [h(0), NOISE, h(1)])

    pairs = find_twin_frames(main, brothers, reverse_main_and_twin=True)

    assert [(p["main"], p["twin"]) for p in pairs] == [(0, 10), (2, 11)]


def test_drops_frames_sharing_the_same_twin():
    main = frames(0, [h(0), h(1), h(1), h(2)])
    brothers = frames(10, [h(0), h(1), h(2)])

    pairs = find_twin_frames(main, brothers)

    assert [(p["main"], p["twin"]) for p in pairs] == [(0, 10), (3, 12)]


def test_drops_twins_out_of_order():
    main = frames(0, [h(0), h(1), h(4), h(3), h(5)])
    brothers = frames(10, [h(0), h(1), h(2), h(3), h(4), h(5)])

    twins = [p["twin"] for p in find_twin_frames(main, brothers)]

    assert twins == [10, 11, 15]


def test_keeps_the_right_neighbour_of_a_wrong_match():
    main = frames(0, [h(0), h(1), h(6), h(3), h(4)])
    brothers = frames(10, [h(0), h(1), h(2), h(3), h(4), h(5), h(6)])

    twins = [p["twin"] for p in find_twin_frames(main, brothers)]

    assert twins == [10, 11, 13, 14]


def test_drops_a_group_of_wrong_matches():
    main = frames(0, [h(0), h(1), h(6), h(7), h(2), h(3), h(4)])
    brothers = frames(10, [h(0), h(1), h(2), h(3), h(4), h(5), h(6), h(7)])

    twins = [p["twin"] for p in find_twin_frames(main, brothers)]

    assert twins == [10, 11, 12, 13, 14]


def test_drops_both_pairs_when_runs_of_the_same_length_disagree():
    # 2 -> 13 and 3 -> 12 cannot both be right, and nothing tells which one is
    main = frames(0, [h(0), h(1), h(3), h(2), h(4)])
    brothers = frames(10, [h(0), h(1), h(2), h(3), h(4)])

    twins = [p["twin"] for p in find_twin_frames(main, brothers)]

    assert twins == [10, 11, 14]


def test_longest_ordered_pairs_of_nothing():
    assert longest_ordered_pairs([], "twin") == []


def test_ignores_frames_without_hash():
    main = frames(0, [h(0), None, h(1)])
    brothers = frames(10, [None, h(0), h(1)])

    pairs = find_twin_frames(main, brothers)

    assert [(p["main"], p["twin"]) for p in pairs] == [(0, 11), (2, 12)]


def pair(main, twin):
    return {"main": main, "twin": twin, "distance": 3}


def test_add_manual_twins_adds_start_and_end():
    twins = add_manual_twins([], (2, 5), (8, 20))

    assert [(t["main"], t["twin"]) for t in twins] == [(2, 5), (8, 20)]


def test_add_manual_twins_replaces_matches_outside_or_on_the_edges():
    found = [pair(2, 6), pair(3, 7), pair(5, 12), pair(8, 19), pair(9, 21)]

    twins = add_manual_twins(found, (2, 5), (8, 20))

    assert [(t["main"], t["twin"]) for t in twins] == [(2, 5), (3, 7), (5, 12), (8, 20)]
