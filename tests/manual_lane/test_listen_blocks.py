"""listen_obs.blocks_of and covering: the clip's cues cut into time blocks; pure functions, not on any production path."""
import math
import random

import pytest

from src.autoslice.manual_lane import listen_obs

CUT_LEN = 100.


def cue(i, a, b):
    return {'id': i, 'start_s': a, 'end_s': b, 'text': 'x'}


def random_clip(seed):
    """A clip's cues: some touching, some overlapping, the first at the clip's start, a long clip's last ones past its
    end, ids not in time order."""
    rng = random.Random(seed)
    cues, t = [], -.5
    for n, i in enumerate(rng.sample(range(1, 60), rng.randint(1, 40))):
        t += rng.choice([-1.5, 0., .2, .6, 1., 3., 8.]) if n else 0.
        cues.append(cue(i, round(t, 2), round(t + rng.uniform(1., 6.), 2)))
    return cues


def inside(cues):
    return sorted((c for c in cues if c['end_s'] > 0 and c['start_s'] < CUT_LEN), key=lambda c: (c['start_s'], c['id']))


SEEDS = range(200)
CAPS = [(3., 1.), (10., 4.), (15., 5.), (30., 10.), (7., 0.)]


@pytest.mark.parametrize('cap_s, min_s', CAPS)
def test_every_cue_is_in_exactly_one_block_and_the_time_order_is_kept(cap_s, min_s):
    for seed in SEEDS:
        cues = random_clip(seed)
        blocks = listen_obs.blocks_of(cues, CUT_LEN, cap_s, min_s)
        assert [i for block in blocks for i in block] == [c['id'] for c in inside(cues)]
        assert all(blocks)


@pytest.mark.parametrize('cap_s, min_s', CAPS)
def test_a_block_is_within_the_cap_unless_it_is_one_cue(cap_s, min_s):
    for seed in SEEDS:
        cues = random_clip(seed)
        by_id = {c['id']: c for c in cues}
        for block in listen_obs.blocks_of(cues, CUT_LEN, cap_s, min_s):
            span = max(by_id[i]['end_s'] for i in block) - min(by_id[i]['start_s'] for i in block)
            assert len(block) == 1 or span <= cap_s


def test_the_order_the_cues_come_in_makes_no_difference_and_neither_does_asking_twice():
    for seed in SEEDS:
        cues = random_clip(seed)
        blocks = listen_obs.blocks_of(cues, CUT_LEN, 10., 4.)
        shuffled = random.Random(seed).sample(cues, len(cues))
        assert listen_obs.blocks_of(shuffled, CUT_LEN, 10., 4.) == blocks == listen_obs.blocks_of(cues, CUT_LEN, 10., 4.)


def test_with_no_cap_there_is_one_block_and_with_no_cues_none():
    for seed in SEEDS:
        cues = random_clip(seed)
        assert listen_obs.blocks_of(cues, CUT_LEN, math.inf, 4.) == (tuple(c['id'] for c in inside(cues)),)
    assert listen_obs.blocks_of([], CUT_LEN, 10., 4.) == ()
    assert listen_obs.blocks_of([cue(1, -3., -1.), cue(2, 101., 105.)], CUT_LEN, 10., 4.) == ()     # wholly outside the clip


def test_the_widest_gap_is_cut_and_each_side_is_cut_again():
    cues = [cue(1, 0., 2.), cue(2, 3., 5.), cue(3, 9., 11.), cue(4, 11.5, 13.), cue(5, 20., 22.)]
    assert listen_obs.blocks_of(cues, CUT_LEN, 30., 0.) == ((1, 2, 3, 4, 5),)
    assert listen_obs.blocks_of(cues, CUT_LEN, 15., 0.) == ((1, 2, 3, 4), (5,))
    assert listen_obs.blocks_of(cues, CUT_LEN, 10., 0.) == ((1, 2), (3, 4), (5,))      # 1-4 is 13 s: its widest gap, 5 s, is cut next


def test_a_cut_that_leaves_a_side_shorter_than_the_minimum_is_chosen_only_when_no_other_exists():
    cues = [cue(1, 0., 1.), cue(2, 6., 8.), cue(3, 8.2, 12.), cue(4, 12.3, 16.)]
    assert listen_obs.blocks_of(cues, CUT_LEN, 14., 0.) == ((1,), (2, 3, 4))           # the widest gap, a 1 s side
    assert listen_obs.blocks_of(cues, CUT_LEN, 14., 3.) == ((1, 2, 3), (4,))           # the 5 s gap would leave a 1 s block: the next widest is cut
    assert listen_obs.blocks_of(cues, CUT_LEN, 14., 50.) == ((1,), (2, 3, 4))          # nothing is long enough: every cut is a candidate


def test_a_tie_goes_to_the_cut_nearest_the_middle_then_to_the_earlier():
    even = [cue(1, 0., 1.), cue(2, 2., 3.), cue(3, 4., 5.), cue(4, 6., 7.)]           # three 1 s gaps; the middle one is nearest the middle
    assert listen_obs.blocks_of(even, CUT_LEN, 5., 0.) == ((1, 2), (3, 4))
    mirrored = [cue(1, 0., 1.), cue(2, 2., 3.), cue(3, 6., 7.), cue(4, 8., 9.), cue(5, 10., 11.)]    # the 3 s gap is widest, alone
    assert listen_obs.blocks_of(mirrored, CUT_LEN, 8., 0.) == ((1, 2), (3, 4, 5))
    equal_distance = [cue(1, 0., 1.), cue(2, 2., 3.), cue(3, 4., 5.)]                 # cuts at 1.5 and 3.5 of a block 0-5, middle 2.5
    assert listen_obs.blocks_of(equal_distance, CUT_LEN, 3., 0.) == ((1,), (2, 3))


def test_overlapping_cues_make_a_negative_gap_measured_from_the_latest_end_before():
    # cue 1 runs to 20 s over cues 2 and 3: only the boundary before cue 4 is a gap (0.5 s).  Measured from cue 3's
    # end alone, the boundary 2|3 (3 s) would look the wider one.
    cues = [cue(1, 0., 20.), cue(2, 2., 3.), cue(3, 6., 18.), cue(4, 20.5, 22.)]
    assert listen_obs.blocks_of(cues, CUT_LEN, 21., 0.) == ((1, 2, 3), (4,))


def test_covering_gives_the_blocks_that_hold_an_asked_cue_in_time_order():
    for seed in SEEDS:
        cues = random_clip(seed)
        blocks = listen_obs.blocks_of(cues, CUT_LEN, 10., 4.)
        ids = [i for block in blocks for i in block]
        asked = random.Random(seed).sample(ids, max(1, len(ids) // 3))
        got = listen_obs.covering(blocks, asked)
        assert set(asked) <= {i for block in got for i in block}                   # every asked cue is in a block given
        assert all(set(block) & set(asked) for block in got)                       # and no block is given without one
        assert list(got) == [b for b in blocks if b in got]                        # in the order of the blocks
    assert listen_obs.covering(((1, 2), (3,)), [9]) == ()
