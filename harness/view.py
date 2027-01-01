"""What the model knows of the screen in one session. Sent like video: a whole screen now and then, and in between only what is different.
Nothing here knows about any app or page. The size of the text decides alone, so the cost has a limit for every kind of screen."""
import difflib

WHOLE = 'CURRENT SCREEN\n'
CHANGED = 'CHANGES ON THE SCREEN (- is gone, + is new, the rest is as before)\n'
SAME = 'The text on the screen is the same as before.'
HOW = 'The text of the screen comes whole at first and now and then. In between you get only what has changed: lines with - are gone, lines with + are new, everything else is still there and can be used with its number.'
REPEAT = 4                                                           # a whole screen comes again after this many times its size: at most a quarter more to read, and never far back


def delta(old, new):
    """The changed lines, each place with the line before it, so that it is clear where they are."""
    out = []
    for kind, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if kind != 'equal':
            out += ([f'  {new[c - 1]}'] if c else []) + [f'- {x}' for x in old[a:b]] + [f'+ {x}' for x in new[c:d]]
    return '\n'.join(out)


class View:
    def __init__(self): self.lines, self.at, self.size = None, 0, 0  # the screen as the model knows it, how full the context was before the last whole one, and what that one took

    def tell(self, screen, used, whole=False):
        """The text for the model. used: tokens in the context now. whole: something suggests that the model has lost track."""
        old, self.lines = self.lines, screen.split('\n')
        self.size = self.size or used - self.at                      # measured, not estimated: the step with the whole screen has been read by now
        if old is not None and not whole and used - self.at <= (1 + REPEAT) * self.size:
            if old == self.lines:
                return SAME
            changes = delta(old, self.lines)
            if len(changes) < len(screen) / 2:                       # else it is another screen
                return CHANGED + changes
        self.at, self.size = used, 0
        return WHOLE + screen
