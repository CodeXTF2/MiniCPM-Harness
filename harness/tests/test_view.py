"""The screen as the model knows it must always be the screen as it is, whatever changes."""
import random
from harness.view import CHANGED, REPEAT, SAME, WHOLE, View, delta


def lines(r, n): return [f'[{i}] {r.choice(["button", "input", "text"])} "{r.randint(0, 9999)}"' for i in range(n)]


def test_first_whole_then_same_then_only_the_change():
    v, a = View(), [f'[{i}] button "b{i}"' for i in range(50)]
    assert v.tell('\n'.join(a), 0) == WHOLE + '\n'.join(a)
    assert v.tell('\n'.join(a), 10) == SAME
    b = [*a]; b[7] = '[7] button "pressed"'
    assert v.tell('\n'.join(b), 20) == CHANGED + '  [6] button "b6"\n- [7] button "b7"\n+ [7] button "pressed"'


def test_another_screen_comes_whole():
    v, r = View(), random.Random(1)
    v.tell('\n'.join(lines(r, 40)), 0); new = '\n'.join(lines(r, 40))
    assert v.tell(new, 10) == WHOLE + new


def test_whole_again_when_lost_or_far_back():
    v, s = View(), '\n'.join(f'[{i}] button "b"' for i in range(40))
    v.tell(s, 100)
    assert v.tell(s, 200, whole=True) == WHOLE + s
    assert v.tell(s, 1200) == SAME                                   # the whole screen took 1000
    assert v.tell(s, 1200 + REPEAT * 1000) == SAME
    assert v.tell(s, 1201 + REPEAT * 1000) == WHOLE + s


def test_changes_name_every_line_that_went_or_came():
    for seed in range(60):
        r = random.Random(seed); old = lines(r, r.randint(1, 30)); new = [*old]
        for _ in range(r.randint(1, 6)):
            what, at = r.choice(['add', 'drop', 'swap']), r.randint(0, len(new))
            if what == 'add': new.insert(at, f'new {r.random()}')
            elif new[at:at + 1]: new[at:at + 1] = [] if what == 'drop' else [f'other {r.random()}']
        d = delta(old, new).split('\n')
        left = [*old]
        for x in d:
            if x.startswith('- '): left.remove(x[2:])
        assert sorted(left + [x[2:] for x in d if x.startswith('+ ')]) == sorted(new)
