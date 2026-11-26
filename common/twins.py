import sys


def is_sorted(arr):
    for i in range(len(arr) - 1):
        if arr[i] > arr[i + 1]:
            return False
    return True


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

    # NOTE this only works with 1 frame error groups, but I've never found bigger groups in my tests
    bad_indexes = []
    for index, pair in enumerate(pairs):
        # a frame cannot have a lower index than the previous one
        if index > 0 and pair[possibly_bad_side] < pairs[index - 1][possibly_bad_side]:
            bad_indexes.append(index)
        # a frame cannot have a higher index than the next one
        if (
            index < len(pairs) - 1
            and pair[possibly_bad_side] > pairs[index + 1][possibly_bad_side]
        ):
            bad_indexes.append(index)

    for bad_index in sorted(bad_indexes, reverse=True):
        pairs.pop(bad_index)

    pairs_twin_indexes = [pair[possibly_bad_side] for pair in pairs]
    if not is_sorted(pairs_twin_indexes):
        print(
            "Found a case unhandled by the software: too much unordered groups of frames"
        )
        sys.exit(1)

    return pairs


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
