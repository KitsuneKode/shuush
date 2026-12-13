"""Small CPU-only acoustic classifier for isolated, endpointed phrases."""
from pathlib import Path

import numpy as np

PHRASE = "hey kuwai"
COMMANDS = ("open launcher", "open settings", "show shortcuts", "show system",
            "show calendar", "show displays", "open controls", "show sound")
LABELS = (PHRASE, *COMMANDS)
MODEL = Path(__file__).with_name("kuwai-voice.npz")
WINDOW = np.hanning(400)
EDGES = np.unique(np.geomspace(4, 224, 25).round().astype(int))


def features(pcm):
    audio = np.frombuffer(pcm, dtype="<i2").astype(float)
    if not 4000 <= len(audio) <= 40000:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(audio, 400)[::160]
    power = np.square(frames).mean(axis=1)
    active = np.flatnonzero(power > max(60**2, power.max() * 0.008))
    if len(active) < 14:
        return None
    frames = frames[max(0, active[0] - 3):active[-1] + 5]
    spectrum = abs(np.fft.rfft(frames * WINDOW, 512)) ** 2
    bands = np.add.reduceat(spectrum, EDGES, axis=1)[:, :-1]
    log = np.log(bands + bands.max() * 0.0001)
    log -= log.mean(axis=0)
    # Pool into a fixed number of time bins so speaking rate isn't a label.
    pooled = np.stack([part.mean(axis=0) for part in np.array_split(log, 16) if len(part)])
    if len(pooled) != 16:
        return None
    return pooled.ravel() / max(1e-9, np.linalg.norm(pooled))


class Classifier:
    def __init__(self, path=MODEL):
        with np.load(path, allow_pickle=False) as model:
            if tuple(model["labels"]) != LABELS:
                raise ValueError("Wake model does not match this command list")
            self.weights = model["weights"]
            self.templates = model["templates"].astype("f") / 512
            self.wake = model["wake"]

    def predict(self, pcm):
        x = features(pcm)
        if x is None:
            return ""
        similarity = np.einsum("ij,j->i", self.templates, x.astype("f"))
        scores = np.einsum("i,ij->j", similarity ** 2, self.weights)
        second, best = np.argsort(scores)[-2:]
        threshold = 0.57 if best == 0 else 0.53
        if scores[best] < threshold or scores[best] - scores[second] < 0.35:
            return ""
        if best == 0 and similarity[self.wake].max() <= similarity[~self.wake].max() + 0.01:
            return ""
        return LABELS[best]
