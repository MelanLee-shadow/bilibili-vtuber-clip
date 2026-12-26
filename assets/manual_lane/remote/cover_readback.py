"""What a reader who was not told the cover words read on the cover, against the words (70-cover; cover_thumb.py's punchline axis).

`compare(lines, punch_line, copied)` -> {"pass", "reason", "doubts", "unread", "small"}.  One reading passes when
- the whole picture has at most `len // PER_MISREAD` characters copied wrong (each line's edit cost inside the copy, summed),
- the punchline group (the lines that are part of `punch_line`) has at most its own `len // PER_MISREAD` of them, and
- no line is copied wrong in more than half of its characters (`cost * 2 > len`: garbled into other words).
Only letters, digits and Chinese characters count.  The reader is asked to copy in simplified characters (cover_thumb.md).
A failing reading lists its misreads in `doubts` ([shown, read_as], for the second-font redraw) and the punchline characters it left
out in `unread`; a passing one lists what it tolerated in `small`. """
import unicodedata

UNREAD = "□"
PER_MISREAD = 8         # one character copied wrong is allowed per 8 characters (the whole picture; the punchline group alone)


def chars(text):
    """The characters a reader is asked to copy, as (folded, as written): letters, digits and Chinese characters (case and width folded
    for the comparison, kept as written for the doubt), and □."""
    out = []
    for c in str(text):
        for f in unicodedata.normalize("NFKC", c).casefold():
            if f.isalnum() or f == UNREAD:
                out.append((f, c))
    return out


def align(line, copy):
    """The cheapest alignment of all of `line` inside `copy` (free ends in `copy`; both folded strings): (cost, [(i, j or None)]).
    Among equal-edit alignments within the same copied line, substitution beats deletion+skip so trailing misreads are doubts."""
    n, m = len(line), len(copy)
    cost = [[(0, 0)] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        cost[i][0] = (i, i)
        for j in range(1, m + 1):
            sub_e = int(line[i - 1] != copy[j - 1])
            cost[i][j] = min(
                (cost[i - 1][j - 1][0] + sub_e, cost[i - 1][j - 1][1]),
                (cost[i - 1][j][0] + 1, cost[i - 1][j][1] + 1),
                (cost[i][j - 1][0] + 1, cost[i][j - 1][1] + 1),
            )
    j = min(range(m + 1), key=lambda k: cost[n][k])
    best, pairs, i = cost[n][j][0], [], n
    while i > 0:
        sub_e = int(line[i - 1] != copy[j - 1]) if j > 0 else 2
        if j > 0 and cost[i][j] == (cost[i - 1][j - 1][0] + sub_e, cost[i - 1][j - 1][1]):
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif cost[i][j] == (cost[i - 1][j][0] + 1, cost[i - 1][j][1] + 1):
            pairs.append((i - 1, None))
            i -= 1
        else:
            j -= 1
    return best, pairs[::-1]


def _best_fit(folded, segments, full_copy):
    full_folded = "".join(f for f, _ in full_copy)
    best_seg = None
    offset = 0
    for seg in segments:
        seg_folded = "".join(f for f, _ in seg)
        if seg_folded:
            c, pairs = align(folded, seg_folded)
            shifted = [(i, (j + offset) if j is not None else None) for i, j in pairs]
            cand = (c, sum(1 for _, j in shifted if j is None), shifted)
            if best_seg is None or cand[:2] < best_seg[:2]:
                best_seg = cand
        offset += len(seg)
    full_c, full_pairs = align(folded, full_folded)
    if best_seg is not None and best_seg[0] <= full_c:
        return best_seg[0], best_seg[2]
    return full_c, full_pairs


def compare(lines, punch_line, copied):
    segments = [chars(str(t)) for t in (copied or ())]
    copy = [ch for seg in segments for ch in seg]
    punch = "".join(f for f, _ in chars(punch_line))
    misread, unread, why = [], [], []
    total_n = total_bad = punch_n = punch_bad = 0
    garbled = False
    # Match the entire contiguous punch group, not a substring repeated in an earlier line.
    # Ordinary free-position blocks may put it first, while a side stack always ends with it.
    rows = [chars(raw) for raw in list(lines) or [punch_line]]
    texts = ["".join(f for f, _ in row) for row in rows]
    punch_rows = next((range(i, j) for j in range(len(rows), 0, -1) for i in range(j - 1, -1, -1)
                       if punch and "".join(texts[i:j]) == punch), ())
    for index, (raw, line, folded) in enumerate(zip(list(lines) or [punch_line], rows, texts)):
        if not folded:
            continue
        in_punch = index in punch_rows
        cost, pairs = _best_fit(folded, segments, copy)
        total_n += len(folded)
        total_bad += cost
        if in_punch:
            punch_n += len(folded)
            punch_bad += cost
        if cost * 2 > len(folded):
            garbled = True
            if in_punch:
                unread.extend(c for _, c in line)
            why.append(f"「{raw}」在小图里糊成别的话（{len(folded)} 字错 {cost} 字）")
            continue
        for i, j in pairs:
            shown = line[i][1]
            if j is not None and copy[j][0] == line[i][0]:
                continue
            if j is None or copy[j][0] == UNREAD:
                if in_punch:
                    unread.append(shown)
                why.append(f"「{shown}」没读出")
            elif [shown, copy[j][1]] not in misread:
                misread.append([shown, copy[j][1]])
                why.append(f"“{shown}”抄成了“{copy[j][1]}”")
    allowed, punch_allowed = total_n // PER_MISREAD, punch_n // PER_MISREAD
    ok = not garbled and total_bad <= allowed and punch_bad <= punch_allowed
    count = f"全图 {total_n} 字错 {total_bad} 字（可容 {allowed}），笑点 {punch_n} 字错 {punch_bad} 字（可容 {punch_allowed}）"
    shown_copy = " / ".join(str(t) for t in copied or ())
    if ok:
        reason = f"不看封面字逐字抄出「{shown_copy}」：" + ("与封面字一致" if not total_bad else f"{count}，在容错内：" + "；".join(dict.fromkeys(why)))
        return {"pass": True, "reason": reason, "doubts": [], "unread": [], "small": misread}
    reason = f"不看封面字逐字抄出「{shown_copy}」：{count}：" + "；".join(dict.fromkeys(why))
    return {"pass": False, "reason": reason, "doubts": misread, "unread": list(dict.fromkeys(unread)), "small": []}
