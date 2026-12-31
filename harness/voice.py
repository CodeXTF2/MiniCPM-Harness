"""The microphone (/voice), in the form live mode wants it: mono, 16 kHz, one second for every beat."""
import array, asyncio, base64, math, time
from collections import deque

RATE, BLOCK, SECOND = 16000, 800, 20                                 # samples a second, samples in a block, blocks in a second
KEEP = 30                                                            # seconds kept while the model is busy with something else
QUIET = 0.006                                                        # a second without a louder block holds no speech


class Mic:
    """Records from the default microphone of Windows from now until close()."""
    def __init__(self):
        try:
            import sounddevice as sd                                 # only here: nobody needs it without /voice
        except (ImportError, OSError) as e:
            raise OSError(f'the package sounddevice is missing or broken ({e}). Install it with: python -m pip install -r requirements.txt') from None
        self.blocks, self.levels = deque(maxlen=KEEP * SECOND), deque([0.0] * 16, maxlen=16)
        self.closed, self.last = False, time.monotonic()
        try:
            self.stream = sd.RawInputStream(samplerate=RATE, blocksize=BLOCK, channels=1, dtype='float32', callback=self._take)
            self.name = sd.query_devices(self.stream.device, 'input')['name']
            self.stream.start()
        except (sd.PortAudioError, ValueError) as e:
            raise OSError(f'no microphone could be opened ({e}). Check the input device and the microphone permission in the Windows settings') from None

    def _take(self, data, frames, clock, status):
        """Runs in the thread of the sound driver."""
        samples = array.array('f', bytes(data))
        level = math.sqrt(sum(x * x for x in samples) / max(1, len(samples)))
        self.blocks.append((samples.tobytes(), level))
        self.levels.append(level)
        self.last = time.monotonic()

    @property
    def alive(self):
        return not self.closed and time.monotonic() - self.last < 3   # an unplugged microphone just stops sending

    @property
    def behind(self):
        """Is there another whole second already?"""
        return len(self.blocks) >= SECOND

    async def second(self):
        """The next second, base64, or None when the microphone is gone. Waits until it is complete. When late, silence is left out, never speech."""
        while len(self.blocks) >= 2 * SECOND and max(self.blocks[i][1] for i in range(SECOND)) < QUIET:
            self._next()
        while not self.behind:
            if not self.alive:
                return None
            await asyncio.sleep(0.02)
        return base64.b64encode(self._next()).decode()

    def _next(self):
        return b''.join(self.blocks.popleft()[0] for _ in range(SECOND))

    def close(self):
        if not self.closed:
            self.closed = True
            self.stream.close()
