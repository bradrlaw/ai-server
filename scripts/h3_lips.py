#!/usr/bin/env python3
"""Do the lips move with the voice? Used by `h3_trailer.py review`; run it by hand on any clip:

  venvs/comfyui-048/bin/python scripts/h3_lips.py strips.jpg clip.mp4 [clip2.mp4 ...]

Lip opening (InsightFace 106 landmarks, in eye distances) is correlated with the loudness of the voice, within 3 frames.
Measured with a clean voice track: 0.50-0.67 when he visibly speaks, 0.07 with a shut mouth. It is a hint, so look at the strip too.
"""
import os, sys
import cv2
import numpy as np

OK = 0.25
_app = None


def _faces(img):
    global _app
    if _app is None:
        from insightface.app import FaceAnalysis
        _app = FaceAnalysis('buffalo_l', root='/srv/ai/comfyui/models/insightface', providers=['CPUExecutionProvider'],
                            allowed_modules=['detection', 'landmark_2d_106'])
        _app.prepare(ctx_id=-1, det_size=(640, 640))
    return _app.get(img)


def lips(path, voice16k, fps=24, cells=14):
    """-> (correlation or None, strip image of the mouth while the voice is on). Biggest face only."""
    v, gap, crops = cv2.VideoCapture(path), [], []
    while True:
        ok, img = v.read()
        if not ok:
            break
        gap.append(np.nan)
        crops.append(np.zeros((90, 130, 3), np.uint8))
        faces = _faces(img)
        if not faces:
            continue
        f = max(faces, key=lambda z: z.bbox[2] - z.bbox[0])
        m, eye = f.landmark_2d_106[52:72], np.linalg.norm(f.kps[0] - f.kps[1])
        c = m.mean(0)
        mid = np.sort(m[abs(m[:, 0] - c[0]) < 0.2 * np.ptp(m[:, 0])][:, 1])
        if len(mid) > 1:
            gap[-1] = (mid[len(mid) // 2:].mean() - mid[:len(mid) // 2].mean()) / max(1.0, eye)
        r = max(4, int(0.75 * eye))
        y, x = max(0, int(c[1] - 0.7 * r)), max(0, int(c[0] - r))
        crop = img[y:y + int(1.4 * r), x:x + 2 * r]
        if crop.size:
            crops[-1] = cv2.resize(crop, (130, 90))
    g, hop = np.array(gap), 16000 / fps
    env = np.array([np.sqrt(np.mean(np.r_[0.0, voice16k[int(i * hop):int((i + 1) * hop)]] ** 2)) for i in range(len(g))]) + 1e-6
    on = np.flatnonzero(env > env.max() * 10 ** (-25 / 20))
    pick = on[np.linspace(0, len(on) - 1, cells).astype(int)]
    strip = np.concatenate([cv2.putText(crops[i].copy(), str(i), (3, 14), 0, 0.45, (0, 255, 255), 1) for i in pick], 1)
    e, best = np.log10(env), None
    for lag in range(-3, 4):
        a, b = np.roll(e, lag)[4:-4], g[4:-4]
        use = ~np.isnan(b)
        if use.sum() >= 24 and b[use].std() > 0:
            r = float(np.corrcoef(a[use], b[use])[0, 1])
            best = r if best is None else max(best, r)
    return best, strip


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from h3_trailer import _audio16k
    strips = []
    for f in sys.argv[2:]:
        r, s = lips(f, _audio16k(f))
        strips.append(s)
        print(f"{f}: lip match {'no face' if r is None else f'{r:.2f}'}")
    cv2.imwrite(sys.argv[1], np.concatenate(strips, 0))
