"""Sound helpers for scripts/h3_trailer.py: score MMAudio takes, steady room tone, fixed-gain levels (ADR-0058).

Rule: every gain here is constant over a clip. Anything that follows the signal (separation of plain noise, expanders,
single-pass loudnorm) makes a quiet background swell and pump, which is far more audible than the background itself.
"""
import numpy as np
import soundfile as sf

SR = 44100


def read(path):
    """-> mono float array at SR."""
    x, sr = sf.read(path, always_2d=True)
    m = x.mean(1)
    if sr != SR:
        import torch
        import torchaudio
        m = torchaudio.functional.resample(torch.from_numpy(m).float(), sr, SR).numpy().astype('float64')
    return m


def env(m, win=0.05):
    w = int(SR * win)
    n = len(m) // w
    return 10 * np.log10((m[:n * w].reshape(n, w) ** 2).mean(1) + 1e-12) if n else np.array([-120.0])


def band(m, lo=None, hi=None):
    from scipy.signal import butter, sosfilt
    sos = butter(4, lo, 'hp', fs=SR, output='sos') if hi is None else butter(4, [lo, hi], 'bp', fs=SR, output='sos')
    return sosfilt(sos, m)


def db(x):
    return 10 ** (x / 20)


def level(m, target_db, floor_db=None):
    """80 Hz high-pass, then one gain that puts the loud parts (95th percentile of 100 ms RMS) at target_db.
    floor_db caps the median, so a take that is mostly steady noise can't sit at the level of an impact."""
    m = band(m, 80)
    e = env(m, 0.1)
    gain = target_db - np.percentile(e, 95)
    if floor_db is not None:
        gain = min(gain, floor_db - np.median(e))
    return m * db(gain)


def voice_level(m, lufs):
    import pyloudnorm
    cur = pyloudnorm.Meter(SR).integrated_loudness(m)
    return m * db(lufs - cur) if np.isfinite(cur) else m


def speech_seconds(m):
    """Speech found by Silero VAD after normalising the level, so quiet murmur counts too."""
    import torch
    import torchaudio
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    a = torchaudio.functional.resample(torch.from_numpy(m.copy()).float(), SR, 16000).numpy()
    a = (a / (np.abs(a).max() + 1e-9) * 0.5).astype('float32')
    return sum(t['end'] - t['start'] for t in get_speech_timestamps(a, VadOptions(threshold=0.5))) / 16000


def score_effects(raw):
    """Quality of one MMAudio take. Levels are relative to its own loud parts, so they don't depend on the mix.
    speech: seconds of murmur. hiss: loudest noise between the events (dB below them). contrast: events vs floor."""
    m = level(raw, 0.0)
    lo, hi, full = env(band(m, 80, 1500)), env(band(m, 2000)), env(m)
    event = lo > np.median(lo) + 10
    event[1:] |= event[:-1].copy()  # the decay of an impact is not hiss
    quiet = ~event
    r = {'speech': round(speech_seconds(m), 2),
         'hiss': round(float(np.percentile(hi[quiet], 97)), 1) if quiet.sum() > 2 else -99.0,
         'contrast': round(float(np.percentile(full, 95) - np.median(full)), 1)}
    r['ok'] = bool(r['speech'] < 0.2 and r['hiss'] < -26)
    r['cost'] = round(20 * r['speech'] + max(0, r['hiss'] + 40) + 1.5 * max(0, 12 - r['contrast']), 1)
    return r


def onsets(m, step=0.02):
    """Start times of the clear events (impacts, steps) in a take."""
    e, out = env(level(m, 0.0), step), []
    floor = max(-16, np.median(e) + 10)
    for i in range(len(e)):
        before = e[max(0, i - 3):i].min() if i else -120
        if e[i] > floor and e[i] > before + 9 and (not out or i * step - out[-1] > 0.12):
            out.append(round(i * step, 2))
    return out


def match(a, b, tol=0.1):
    """F1 of two lists of event times: 1.0 = same events, lower for missing, extra or shifted ones."""
    if not a or not b:
        return 1.0 if not a and not b else 0.0
    p = sum(any(abs(x - y) <= tol for y in b) for x in a) / len(a)
    r = sum(any(abs(x - y) <= tol for x in a) for y in b) / len(b)
    return 2 * p * r / (p + r) if p + r else 0.0


def agreement(takes):
    """How well each take's events agree with the other takes. Sounds that follow visible motion land at the same time
    for every seed; invented ones don't, so extra sounds score low."""
    return [round(float(np.mean([match(x, y) for j, y in enumerate(takes) if j != i] or [1.0])), 2) for i, x in enumerate(takes)]


def head_steps(frames, fps, model):
    """Footfall times from the head bob of the largest face, for shots where the feet are out of frame. The head is lowest
    just after the heel lands. Returns [] unless the bob is as regular as a walk or run."""
    from scipy.signal import find_peaks, savgol_filter
    y, h = [], []
    for r in model.predict(list(frames), conf=0.3, verbose=False, device='cpu'):
        b = r.boxes.xyxy.cpu().numpy()
        k = b[np.argmax((b[:, 2] - b[:, 0]) * (b[:, 3] - b[:, 1]))] if len(b) else np.full(4, np.nan)
        y.append((k[1] + k[3]) / 2)
        h.append(k[3] - k[1])
    y, t = np.array(y), np.arange(len(y))
    good = np.isfinite(y)
    if good.mean() < 0.8 or len(y) < fps:
        return []
    y = savgol_filter(np.interp(t, t[good], y[good]), 5, 2)
    peaks, _ = find_peaks(y, prominence=0.06 * np.nanmedian(h), distance=int(0.25 * fps))
    gap = np.diff(peaks) / fps
    if len(peaks) < 3 or gap.max() > 0.95 or gap.std() / gap.mean() > 0.2:
        return []
    return [round(max(0.0, float(x) / fps - 0.06), 2) for x in peaks]


def retime(m, hits):
    """The events of a take moved to `hits` (seconds), one event per hit. Strong, isolated events are used first and none
    twice in a row. Returns None if the take has fewer than two usable events."""
    on = onsets(m)
    ends = on[1:] + [len(m) / SR]
    ev = [(a, min(b - 0.03, a + 0.6)) for a, b in zip(on, ends) if a >= 0.03 and b - a >= 0.2]
    if len(ev) < 2:
        return None
    seg = [m[int((a - 0.03) * SR):int(b * SR)].copy() for a, b in ev]
    peak = np.array([env(x, 0.02).max() for x in seg])
    seg = [x for x, k in zip(seg, peak) if k > peak.max() - 9]
    if len(seg) < 2:
        return None
    out = np.zeros(len(m))
    for i, t in enumerate(hits):
        x = seg[i % len(seg)]
        x = x * db(np.median(peak) - env(x, 0.02).max())  # one gain per step: even loudness
        up, down = int(0.005 * SR), int(0.06 * SR)
        x[:up] *= np.linspace(0, 1, up)
        x[-down:] *= np.linspace(1, 0, down)
        a = int((t - 0.03) * SR)
        x = x[max(0, -a):][:len(out) - max(0, a)]
        out[max(0, a):max(0, a) + len(x)] += x
    return out


def score_room(raw):
    m = band(raw, 80)
    e = env(m, 0.1)[2:-2]
    r = {'speech': round(speech_seconds(m), 2), 'swing': round(float(np.percentile(e, 95) - np.percentile(e, 5)), 1)}
    r['cost'] = round(20 * r['speech'] + r['swing'], 1)
    return r


def score_music(m, speech=True):
    """Quality of one score. A take can come out near-silent for many seconds, end long before the cut does, or sing.
    gaps: seconds more than 20 dB under its loud parts. NaN is saved as a constant, so no variation means no sound."""
    if m.std() < 1e-3:
        return {'gaps': 0.0, 'speech': 0.0, 'cost': 1000.0}
    e = env(m, 1.0)
    r = {'gaps': float((e < np.percentile(e, 90) - 20).sum()), 'speech': round(speech_seconds(m), 1) if speech else 0.0}
    r['cost'] = round(r['gaps'] + 3 * r['speech'], 1)
    return r


def room_tone(raw, seconds, level_db, seed=0):
    """Steady stereo room tone of any length with the colour of `raw`: noise shaped by its smoothed median spectrum.
    Using the recording itself would bring its swells and a loop point; this has neither."""
    m = band(raw, 80)
    w = 4096
    hop = w // 2
    S = np.array([np.abs(np.fft.rfft(m[i:i + w] * np.hanning(w))) ** 2 for i in range(0, len(m) - w, hop)])
    P, f = np.median(S, 0), np.fft.rfftfreq(w, 1 / SR)
    smooth = np.array([P[(f >= x / 1.19) & (f <= x * 1.19)].mean() if x > 0 else 0 for x in f])  # 1/2 octave
    n = int(seconds * SR)
    F = np.fft.rfftfreq(n, 1 / SR)
    amp = np.sqrt(np.interp(F, f, smooth)) * np.clip((F - 40) / 60, 0, 1)
    rng = np.random.default_rng(seed)
    out = np.stack([np.fft.irfft(np.fft.rfft(rng.standard_normal(n)) * amp, n) for _ in range(2)], 1)
    return out * db(level_db) / np.sqrt((out ** 2).mean())


def fades(x, sec):
    n = min(int(sec * SR), len(x) // 2)
    if n:
        r = np.linspace(0, 1, n)[:, None]
        x[:n] *= r
        x[-n:] *= r[::-1]
    return x
