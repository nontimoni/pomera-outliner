"""Display-only staircase bases for a preorder outline page."""


def staircase_bases(rows, anchor_id, base_depth):
    """Rebase the leading branch without flattening other groups.

    Earlier rows keep their original indentation. From the page anchor on,
    a shallower branch starts a new base and its descendants keep their
    relative steps. The captured base does not follow later Tab edits.
    """
    bases = {}
    anchored = False
    floor = base_depth
    for node_id, depth in rows:
        if node_id == anchor_id:
            anchored = True
        if anchored:
            floor = min(floor, depth)
        bases[node_id] = floor if anchored else 0
    return bases
