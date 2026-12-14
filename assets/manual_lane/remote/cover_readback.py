"""What a reader who was not told the cover words read on the cover, against the words (70-cover; cover_thumb.py's punchline axis).

`compare(lines, punch_line, copied)` -> {"pass", "reason", "doubts", "unread", "small"}:
- Punchline: every character must be copied as itself (0 misreads, 0 omissions); misreads enter `doubts` (for second-font redraw).
- Secondary lines: at 180 px feed size a single 1-character minor stroke misread on a >=4-character secondary line is recorded in
  `small` and tolerated, whereas 2+ character errors or a secondary line garbled beyond recognition (`cost * 2 > len(folded)`)
  fails `pass` (`False`) so illegible secondary lines never ship under a blanket waiver."""
import unicodedata

UNREAD = "□"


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
    doubts, unread, small, why = [], [], [], []
    small_ok = True
    for raw in list(lines) or [punch_line]:
        line = chars(raw)
        folded = "".join(f for f, _ in line)
        if not folded:
            continue
        in_punch = bool(punch) and (folded in punch or punch in folded)
        cost, pairs = _best_fit(folded, segments, copy)
        if cost * 2 > len(folded):
            if in_punch:
                unread.extend(c for _, c in line)
                why.append(f"没抄出「{raw}」")
            else:
                small_ok = False
                why.append(f"副行「{raw}」在小图里糊成别的话")
            continue
        line_bad = 0
        for i, j in pairs:
            shown = line[i][1]
            if j is not None and copy[j][0] == line[i][0]:
                continue
            line_bad += 1
            if j is None or copy[j][0] == UNREAD:
                if in_punch:
                    unread.append(shown)
                    why.append(f"「{shown}」没读出")
            elif not in_punch:
                small.append([shown, copy[j][1]])
                if len(folded) < 4 or line_bad > 1:
                    if [shown, copy[j][1]] not in doubts:
                        doubts.append([shown, copy[j][1]])
            elif [shown, copy[j][1]] not in doubts:
                doubts.append([shown, copy[j][1]])
                why.append(f"“{shown}”抄成了“{copy[j][1]}”")
        if not in_punch and (line_bad > 1 or (line_bad == 1 and len(folded) < 4)):
            small_ok = False
            why.append(f"副行「{raw}」在小图里抄错 {line_bad} 字")
    ok = not doubts and not unread and small_ok
    reason = f"不看封面字逐字抄出「{' / '.join(str(t) for t in copied or ())}」：" + ("与封面字一致" if ok else "；".join(dict.fromkeys(why)))
    if small and ok:
        reason += "（小字行抄错不算：" + "、".join(f"“{a}”抄成“{b}”" for a, b in small) + "）"
    return {"pass": ok, "reason": reason, "doubts": doubts, "unread": list(dict.fromkeys(unread)), "small": small}
