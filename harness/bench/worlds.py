"""Two small tasks drawn in memory, to compare ways of driving the model. Nothing here touches the real screen."""
import base64, io, random
from PIL import Image, ImageDraw, ImageFont

FONT = 'C:/Windows/Fonts/segoeui.ttf'
def font(n): return ImageFont.truetype(FONT, n)
def jpeg(im):
    b = io.BytesIO(); im.save(b, 'JPEG', quality=85)
    return base64.b64encode(b.getvalue()).decode()

def fn(name, description, **props):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {'type': 'object', 'properties': props, 'required': list(props)}}}


class Game:
    """2048. Runs until the time is up."""
    goal = 'Play the 2048 game with the arrow keys. Keep making moves, one after another, until the user says stop. Merge equal tiles and try to reach a high score.'
    tools = [fn('press_key', 'Press one arrow key in the game.', key={'type': 'string', 'enum': ['up', 'down', 'left', 'right']})]
    interrupt = 'From now on only use left and down.'

    def __init__(self, seed=1):
        self.r = random.Random(seed); self.g = [[0] * 4 for _ in range(4)]; self.score = 0; self.moves = self.wasted = 0; self.done = False; self.keys = []
        self.add(); self.add()

    def add(self):
        e = [(y, x) for y in range(4) for x in range(4) if not self.g[y][x]]
        if e:
            y, x = self.r.choice(e); self.g[y][x] = 2 if self.r.random() < .9 else 4

    def slide(self, row):
        a, out = [v for v in row if v], []
        while a:
            if len(a) > 1 and a[0] == a[1]:
                out.append(a[0] * 2); self.score += a[0] * 2; a = a[2:]
            else:
                out.append(a.pop(0))
        return out + [0] * (4 - len(out))

    def do(self, name, args):
        k = str(args.get('key', '')).lower()
        if name != 'press_key' or k not in ('up', 'down', 'left', 'right'):
            return 'ERROR: unknown action'
        old = [r[:] for r in self.g]; g = old
        if k in ('up', 'down'): g = [list(c) for c in zip(*g)]
        if k in ('right', 'down'): g = [r[::-1] for r in g]
        g = [self.slide(r) for r in g]
        if k in ('right', 'down'): g = [r[::-1] for r in g]
        if k in ('up', 'down'): g = [list(c) for c in zip(*g)]
        self.g = g; self.keys.append(k)
        if g == old:
            self.wasted += 1
            return f'Pressed {k}. Nothing moved, choose another direction.'
        self.moves += 1; self.add()
        if not any(0 in r for r in self.g) and not any(self.g[y][x] == self.g[y][x + 1] for y in range(4) for x in range(3)) and not any(self.g[y][x] == self.g[y + 1][x] for y in range(3) for x in range(4)):
            self.__init__(self.r.random()); return f'Pressed {k}. Game over, a new game started.'
        return f'Pressed {k}. The tiles moved.'

    def text(self):
        return f'2048 game. Score {self.score}. Rows from the top: ' + ' / '.join(' '.join(str(v or '.') for v in r) for r in self.g)

    def picture(self):
        im = Image.new('RGB', (640, 480), '#faf8ef'); d = ImageDraw.Draw(im)
        d.text((16, 16), f'2048   Score {self.score}', fill='#776e65', font=font(26))
        for y in range(4):
            for x in range(4):
                v = self.g[y][x]; b = (150 + x * 95, 70 + y * 95, 235 + x * 95, 155 + y * 95)
                d.rounded_rectangle(b, 8, fill='#cdc1b4' if not v else ('#eee4da' if v < 8 else '#f2b179' if v < 64 else '#edcf72'))
                if v: d.text((b[0] + 42, b[1] + 42), str(v), fill='#554c44', font=font(34), anchor='mm')
        return jpeg(im)

    def report(self):
        return {'moves': self.moves, 'wasted': self.wasted, 'score': self.score}


class Tickets:
    """Sort 12 tickets by rule, then report a code that only appears at the end."""
    goal = ('Sort every support ticket by clicking a button: Billing for payments, invoices and refunds; Technical for errors, crashes and login problems; Sales for prices, '
            'quotes and new orders. When no tickets are left, a final code appears. Then call done with that code.')
    tools = [fn('click', 'Click a button on the page.', button={'type': 'string', 'enum': ['Billing', 'Technical', 'Sales', 'Next page']}),
             fn('done', 'Call this only when every ticket is sorted. Reports the final code.', code={'type': 'string'})]
    interrupt = None
    ALL = [('I was charged twice this month', 'Billing'), ('The app crashes when I open a file', 'Technical'), ('How much is the plan for 50 people?', 'Sales'), ('I need a copy of my invoice', 'Billing'),
           ('It says wrong password but it is right', 'Technical'), ('We want to order 20 more licences', 'Sales'), ('Please refund my last payment', 'Billing'), ('Error 504 on every page', 'Technical'),
           ('Can you send a quote for our school?', 'Sales'), ('My card was declined, how do I pay?', 'Billing'), ('The export button does nothing', 'Technical'), ('Is there a discount for yearly plans?', 'Sales')]

    def __init__(self, seed=1):
        self.q = self.ALL[:]; random.Random(seed).shuffle(self.q)
        self.i = self.right = self.moves = self.wasted = 0; self.done = False; self.between = False; self.code = str(random.Random(seed + 7).randint(1000, 9999)); self.answer = None

    def do(self, name, args):
        if name == 'done':
            self.answer = str(args.get('code')); self.done = True
            return 'Finished.'
        b = args.get('button')
        if self.i >= 12: self.wasted += 1; return 'Nothing left to click. All tickets are sorted.'
        if self.between:                                             # every 4 tickets the page has to be turned
            if b != 'Next page': self.wasted += 1; return 'Nothing happened. This page is finished.'
            self.between = False; self.moves += 1; return 'Opened the next page.'
        if b not in ('Billing', 'Technical', 'Sales'): self.wasted += 1; return 'Nothing happened. Sort this ticket first.'
        self.right += b == self.q[self.i][1]; self.i += 1; self.moves += 1
        self.between = self.i % 4 == 0 and self.i < 12
        return f'Ticket {self.i} sorted as {b}.'

    def text(self):
        if self.i >= 12: return f'Ticket desk. All 12 tickets are sorted. Final code: {self.code}'
        if self.between: return f'Ticket desk. This page is finished, {self.i} of 12 sorted. Button: Next page'
        return f'Ticket desk. Ticket {self.i + 1} of 12: "{self.q[self.i][0]}". Buttons: Billing, Technical, Sales'

    def picture(self):
        im = Image.new('RGB', (640, 480), 'white'); d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 640, 50), fill='#234'); d.text((16, 10), 'Ticket desk', fill='white', font=font(24))
        d.multiline_text((30, 120), self.text().replace('. ', '.\n').replace(' Buttons', '\nButtons'), fill='#222', font=font(22), spacing=12)
        for n, b in enumerate([] if self.i >= 12 else ['Next page'] if self.between else ['Billing', 'Technical', 'Sales']):
            d.rounded_rectangle((40 + n * 190, 350, 210 + n * 190, 410), 8, fill='#2b6cb0'); d.text((125 + n * 190, 380), b, fill='white', font=font(22), anchor='mm')
        return jpeg(im)

    def report(self):
        return {'sorted': self.i, 'right': self.right, 'wasted': self.wasted, 'code_ok': self.answer == self.code, 'finished': self.done}


DONE = fn('done', 'Call this only when everything the user asked for is finished. It ends the task.', result={'type': 'string', 'description': 'what was achieved'})

class TenMoves(Game):
    """Has an exact end that nothing on the screen announces."""
    goal = 'In the 2048 game make exactly 10 moves that move the tiles. Then stop by calling done.'
    tools, interrupt = Game.tools + [DONE], None
    def do(self, name, args):
        if name == 'done': self.done = True; return 'Finished.'
        r = super().do(name, args); return r + f' Moves that moved the tiles so far: {self.moves}.'
    def report(self): return {**super().report(), 'finished': self.done, 'exact': self.done and self.moves == 10}

class Score60(TenMoves):
    goal = 'Play the 2048 game until the score is 60 or more. Then stop by calling done.'
    def do(self, name, args):
        self.over = getattr(self, 'over', 0) + (name == 'press_key' and self.score >= 60)      # moves after the goal was reached
        return super().do(name, args)
    def report(self): return {**Game.report(self), 'finished': self.done, 'over': getattr(self, 'over', 0), 'exact': self.done and self.score >= 60 and not getattr(self, 'over', 0)}
