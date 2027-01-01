"""The microphone (/voice), in the form live mode wants it: mono, 16 kHz, one second for every beat."""
import array, asyncio, base64, math, threading, time
from collections import deque

RATE, BLOCK, SECOND = 16000, 800, 20                                 # samples a second, samples in a block, blocks in a second
KEEP = 30                                                            # seconds kept while the model is busy with something else
QUIET = 0.006                                                        # a second without a louder block holds no speech
REMIND = 3                                                           # how often the model is told that somebody spoke, until it takes it in
START, PAUSE, LEAD = 4, 14, 6                                        # blocks: loud ones that make speech, quiet ones that end it, and what is kept from before it


class Mic:
    """Records from the default microphone of Windows from now until close()."""
    def __init__(self):
        try:
            import sounddevice as sd                                 # only here: nobody needs it without /voice
        except (ImportError, OSError) as e:
            raise OSError(f'the package sounddevice is missing or broken ({e}). Install it with: python -m pip install -r requirements.txt') from None
        self.reset()
        try:
            self.stream = sd.RawInputStream(samplerate=RATE, blocksize=BLOCK, channels=1, dtype='float32', callback=self._take)
            self.name = sd.query_devices(self.stream.device, 'input')['name']
            self.stream.start()
        except (sd.PortAudioError, ValueError) as e:
            raise OSError(f'no microphone could be opened ({e}). Check the input device and the microphone permission in the Windows settings') from None

    def reset(self):
        self.blocks, self.levels = deque(maxlen=KEEP * SECOND), deque([0.0] * 16, maxlen=16)      # a block: (sound, is it loud, does speech end here)
        self.lock, self.before = threading.Lock(), True              # before: nothing of the next speech has been handed out
        self.closed, self.last = False, time.monotonic()
        self.noise, self.loud, self.calm, self.since = QUIET, 0, 0, None      # since: when the user began to speak
        self.spoke = 0                                               # reminders left: somebody has finished speaking, all of it was handed out by second(), and the model has not taken it in

    def _take(self, data, frames, clock, status):
        """Runs in the thread of the sound driver."""
        samples = array.array('f', bytes(data))
        level = math.sqrt(sum(x * x for x in samples) / max(1, len(samples)))
        with self.lock:
            ends = self._ends(level)
            self.blocks.append((samples.tobytes(), self.calm == 0, ends))
        self.levels.append(level)
        self.last = time.monotonic()

    def _ends(self, level):
        """Follows the speech. True when it has just ended. What it means, and whom it is for, is up to the model."""
        loud = level > max(QUIET, 3 * self.noise)
        self.noise += (level - self.noise) * (0.002 if level > self.noise else 0.2)        # music or a fan becomes background after a while
        self.loud, self.calm = (min(START, self.loud + 1), 0) if loud else (max(0, self.loud - 1), self.calm + 1)
        if self.since is None and self.loud == START:
            self.since = time.monotonic()
        if self.since is None or self.calm < PAUSE:
            return False
        self.since, self.loud = None, 0
        return True

    @property
    def speaking(self):
        since = self.since                                           # after 20 s it is rather music or a video
        return since is not None and time.monotonic() - since < 20

    @property
    def talking(self):
        """Is somebody speaking now, or has the model not taken it in yet?"""
        return self.spoke > 0 or self.speaking or any(b[2] for b in list(self.blocks))

    @property
    def alive(self):
        return not self.closed and time.monotonic() - self.last < 3   # an unplugged microphone just stops sending

    @property
    def behind(self):
        """Has more been said already, enough for another second?"""
        b = list(self.blocks)
        return any(x[2] for x in b) or len(b) >= SECOND and any(x[1] for x in b)

    async def second(self, wait=False):
        """The next second, base64, or None when the microphone is gone. Only speech takes its time: silence comes at once, so that nobody has to wait for it,
        and the end of a sentence comes as soon as it is known. wait: nothing at all until somebody speaks."""
        while True:
            with self.lock:
                part = self._next()
            if part or part is not None and not wait:
                return base64.b64encode(part.ljust(SECOND * BLOCK * 4, b'\0')).decode()
            if not self.alive:
                return None
            await asyncio.sleep(0.02)

    def _next(self):
        """Sound of up to a second, b'' while nobody speaks, None while it is not complete."""
        b = self.blocks
        if not self.alive and len(b) < SECOND:
            return None
        loud = next((i for i, x in enumerate(b) if x[1]), None)
        end = next((i for i, x in enumerate(b) if x[2]), None)
        if self.since is None and end is None and (loud is None or self.calm >= LEAD):      # nothing, or a click
            while len(b) > LEAD:
                b.popleft()
            return b''
        for _ in range(max(0, (loud or 0) - LEAD) if self.before else 0):                   # the silence before the first word
            b.popleft()
            end = end if end is None else end - 1
        self.before = False
        if end is not None and end < SECOND:
            self.spoke, self.before = REMIND, True
            return b''.join(b.popleft()[0] for _ in range(end + 1))
        return b''.join(b.popleft()[0] for _ in range(SECOND)) if len(b) >= SECOND else None

    def close(self):
        if not self.closed:
            self.closed = True
            self.stream.close()
