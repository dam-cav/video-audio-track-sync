import imagehash
import pytest

from common.twins import find_twin_frames, is_sorted


def h(block):
    """Hash with 8 bits set in the given byte, 16 bits away from any other block."""
    return imagehash.hex_to_hash(f"{0xFF << (8 * block):016x}")


NOISE = imagehash.hex_to_hash("0f0f0f0f0f0f0f0f")


def frames(first_index, hashes):
    return [
        {"scene_frame_index": first_index + i, "hash": hash}
        for i, hash in enumerate(hashes)
    ]


def test_is_sorted():
    assert is_sorted([])
    assert is_sorted([1, 1, 2, 5])
    assert not is_sorted([1, 3, 2])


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

    assert is_sorted(twins)
    assert twins[:2] == [10, 11]
    assert twins[-1] == 15


def test_exits_when_unordered_groups_remain():
    main = frames(0, [h(0), h(1), h(5), h(6), h(2), h(3)])
    brothers = frames(10, [h(0), h(1), h(2), h(3), h(4), h(5), h(6)])

    with pytest.raises(SystemExit):
        find_twin_frames(main, brothers)
