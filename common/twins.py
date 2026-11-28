import itertools
import statistics

# how far (s) the time shift of a pair may move from its neighbour's
STRAY_PAIR_TOLERANCE_S = 0.2

# --image-hash choices: imagehash function and hash size (bits per side)
IMAGE_HASHES = {
    "average8": ("average_hash", 8),
    "average16": ("average_hash", 16),
    "phash8": ("phash", 8),
    "phash16": ("phash", 16),
    "dhash8": ("dhash", 8),
    "dhash16": ("dhash", 16),
}


def image_hash(image, name):
    """Hash of a PIL image with one of IMAGE_HASHES."""
    # imported here: common stays importable without third-party packages
    import imagehash

    function, size = IMAGE_HASHES[name]
    return getattr(imagehash, function)(image, size)


def find_twin_frames(
    main_frame_infos, brothers_frame_infos, reverse_main_and_twin=False
):
    # Frames whose image could not be read have no hash and cannot be matched.
    main_frame_infos = [f for f in main_frame_infos if f["hash"] is not None]
    brothers_frame_infos = [f for f in brothers_frame_infos if f["hash"] is not None]

    pairs = []
    for main_frame_info in main_frame_infos:
        current_pair = {
            "main": main_frame_info["scene_frame_index"],
            "twin": None,
            "distance": float("inf"),
        }
        for brothers_frame_info in brothers_frame_infos:
            hamming_distance = main_frame_info["hash"] - brothers_frame_info["hash"]
            if hamming_distance < current_pair["distance"]:
                current_pair["distance"] = hamming_distance
                current_pair["twin"] = brothers_frame_info["scene_frame_index"]
        pairs.append(current_pair)

    # remove bad twins
    # - twin appearing multiple times
    # - twin not in order
    double_twin_indexes = {}
    bad_indexes = []

    # bad side AFTER the reversing
    # the "bad" side is always the one with the most frames
    # if it is the source it will be main (because AFTER reversal it is main)
    # if it is the target it will be twin (because AFTER reversal it is twin)
    possibly_bad_side = "main" if reverse_main_and_twin else "twin"

    for index, pair in enumerate(pairs):
        # if requested to use twin as main
        if reverse_main_and_twin:
            temp_twin = pair["twin"]
            pair["twin"] = pair["main"]
            pair["main"] = temp_twin

        # count frame appearance (will use it to find double appearance)
        if pair[possibly_bad_side] not in double_twin_indexes:
            double_twin_indexes[pair[possibly_bad_side]] = []
        double_twin_indexes[pair[possibly_bad_side]].append(index)

    # remove twin appearing multiple times
    for value in double_twin_indexes.values():
        if len(value) > 1:
            bad_indexes += value

    for bad_index in sorted(bad_indexes, reverse=True):
        pairs.pop(bad_index)

    return longest_ordered_pairs(pairs, possibly_bad_side)


def longest_ordered_pairs(pairs, side):
    """Keep the pairs that belong to every longest run of pairs whose side indexes
    increase.

    Wrong matches show up as pairs out of order: the longest run in order is the one
    most likely right. Where runs of the same length disagree (often one wrong pair
    against one right pair), there is no telling which one is right: both go.
    """
    n = len(pairs)
    # before[i] / after[i]: longest run in order ending / starting with pair i
    before = [1] * n
    after = [1] * n
    for i in range(n):
        for j in range(i):
            if pairs[j][side] < pairs[i][side]:
                before[i] = max(before[i], before[j] + 1)
    for i in reversed(range(n)):
        for j in range(i + 1, n):
            if pairs[i][side] < pairs[j][side]:
                after[i] = max(after[i], after[j] + 1)
    longest = max(before, default=0)
    on_a_longest = [i for i in range(n) if before[i] + after[i] - 1 == longest]
    # every longest run has exactly one pair at each position: a position taken by
    # a single pair is a pair they all share
    positions = [before[i] for i in on_a_longest]
    return [pairs[i] for i in on_a_longest if positions.count(before[i]) == 1]


def add_manual_twins(twins, start, end):
    """Make the user-picked (source, target) start and end pairs the first and last ones."""
    (source_start, target_start), (source_end, target_end) = start, end
    inner = [
        twin
        for twin in twins
        if source_start < twin["main"] < source_end
        and target_start < twin["twin"] < target_end
    ]
    return [
        {"main": source_start, "twin": target_start, "distance": 0},
        *inner,
        {"main": source_end, "twin": target_end, "distance": 0},
    ]


def drop_stray_pairs(twins, source_frame_infos, target_frame_infos):
    """Drop the pairs whose time shift agrees with neither neighbour.

    Between scenes missing in one version, source time = speed * target time + shift,
    with the same shift for all pairs. A missing scene changes the shift from there on;
    a pair matched to a look-alike frame (a flashing scene, a similar shot) moves it for
    that pair only. The first and last pairs are the user's and always stay.
    """
    times = [
        (
            source_frame_infos[twin["main"]]["pts_s"],
            target_frame_infos[twin["twin"]]["pts_s"],
        )
        for twin in twins
    ]
    if len(times) < 3:
        return twins
    speed = statistics.median(
        (s2 - s1) / (t2 - t1) for (s1, t1), (s2, t2) in itertools.pairwise(times)
    )
    shifts = [s - speed * t for s, t in times]
    inner = [
        twins[i]
        for i in range(1, len(twins) - 1)
        if min(abs(shifts[i] - shifts[i - 1]), abs(shifts[i] - shifts[i + 1]))
        <= STRAY_PAIR_TOLERANCE_S
    ]
    return [twins[0], *inner, twins[-1]]


def describe_frame_infos(frame_dict):
    description = {
        "scene_frame_index": f"Scene Frame Index: {frame_dict['scene_frame_index']}",
        "index": f"Index: {frame_dict['index']}",
        "second_index": f"Index inside second: {frame_dict['second_index']}",
        "pts": f"PTS (Timestamp): {frame_dict['pts']}",
        "pts_s": f"PTS (Seconds): {frame_dict['pts_s']:.4f}",
        "pts_ms": f"PTS (Milliseconds): {frame_dict['pts_ms']:.1f}",
        "pts_time": f"PTS (Time): {frame_dict['pts_time']:.4f}",
        "hash": f"Hash String: {frame_dict['hash']!s}",
    }

    for value in description.values():
        print(value)
    print("----------------------------------")
