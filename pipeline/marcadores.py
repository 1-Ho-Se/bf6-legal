"""Encuentra el segundo exacto de cada kill buscando el hit marker NARANJA alrededor de la mira. Sin Gemini.

Uso:  python marcadores.py clip.mp4                 imprime los segundos de cada kill
      python marcadores.py clip.mp4 --ver carpeta   ademas guarda una foto del centro en cada kill
                                                    (con las 4 zonas marcadas) para comprobarlo a ojo
Como funciona: ffmpeg saca solo un cuadrado pequeno del centro a 30 fotos/s. En cada foto se cuentan los
pixeles naranjas en 4 zonas en diagonal alrededor de la mira (donde salen las 4 rayitas del hit marker),
dejando fuera el centro (el enemigo) y los lados (numeros de dano). Kill = al menos 3 de las 4 zonas
se ponen naranjas a la vez.
"""
import json, subprocess, sys
from pathlib import Path
import numpy as np

_NW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BASE = Path(__file__).resolve().parent
P = {                     # se pueden cambiar en config.json -> "hitmarker": {...}
    "lado": 0.16,         # lado del cuadrado central, en fraccion del alto de la pantalla
    "px": 128,            # el cuadrado se reduce a px x px
    "fps": 30,
    "r1": 0.08, "r2": 0.45,   # anillo de las rayitas (fraccion del lado, desde el centro)
    "ancho": 0.07,        # grosor de la diagonal (fraccion del lado)
    "min_px": 6,          # pixeles naranjas minimos para que una zona cuente
    "zonas": 3,           # zonas encendidas a la vez para que sea kill
    "separar": 0.35,      # dos kills a menos de esto (s) = el mismo
}
try:
    P.update(json.loads((BASE / "config.json").read_text(encoding="utf-8")).get("hitmarker", {}))
except Exception:
    pass


def zonas(px, p=P):
    """4 mascaras booleanas (arriba-izq, arriba-der, abajo-izq, abajo-der) sobre la diagonal."""
    c = (px - 1) / 2
    y, x = np.mgrid[0:px, 0:px]
    dx, dy = (x - c) / px, (y - c) / px
    r = np.hypot(dx, dy)
    diag = (np.abs(np.abs(dx) - np.abs(dy)) < p["ancho"]) & (r > p["r1"]) & (r < p["r2"])
    return [diag & (dx < 0) & (dy < 0), diag & (dx > 0) & (dy < 0), diag & (dx < 0) & (dy > 0), diag & (dx > 0) & (dy > 0)]


def naranja(f):
    """f: (..., 3) uint8 RGB -> mascara de naranja tipo hit marker (rojo alto, verde medio, azul bajo)."""
    r, g, b = (f[..., i].astype(np.int16) for i in range(3))
    return (r >= 150) & (r - b >= 90) & (r - g >= 50) & (g >= b - 10) & (g * 4 <= r * 3)


def kills(clip, p=P, ver=None):
    px = p["px"]
    vf = (f"crop=ih*{p['lado']}:ih*{p['lado']}:(iw-ih*{p['lado']})/2:(ih-ih*{p['lado']})/2,"
          f"scale={px}:{px},fps={p['fps']}")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf", vf, "-an", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, creationflags=_NW).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, px, px, 3)
    zs = zonas(px, p)
    res, ult, puntos = [], -9.0, []
    for i in range(0, len(fr), 64):   # por bloques para no gastar memoria
        m = naranja(fr[i:i + 64])
        n = np.stack([(m & z).sum((1, 2)) for z in zs], 1)          # (frames, 4)
        puntos.append((n >= p["min_px"]).sum(1))
    on = np.concatenate(puntos) >= p["zonas"] if puntos else np.array([], bool)
    for k in np.flatnonzero(on & ~np.concatenate([[False], on[:-1]])):   # flanco de subida
        t = k / p["fps"]
        if t - ult > p["separar"]:
            res.append(round(t, 2))
            if ver:
                foto(fr[k], zs, Path(ver) / f"kill_{t:06.2f}.png")
        ult = t
    return res


def foto(f, zs, dst):
    """Guarda el cuadrado central ampliado x3 con las zonas pintadas en verde y el naranja en blanco."""
    img = f.copy()
    borde = np.zeros(zs[0].shape, bool)
    for z in zs:
        borde |= z ^ np.roll(z, 1, 0) | z ^ np.roll(z, 1, 1)
    img[borde] = (0, 255, 0)
    img[naranja(f)] = (255, 255, 255)
    img = img.repeat(3, 0).repeat(3, 1)
    dst.parent.mkdir(parents=True, exist_ok=True)
    h, w, _ = img.shape
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-i", "-",
                    str(dst)], input=img.tobytes(), creationflags=_NW)


if __name__ == "__main__":
    a = sys.argv[1:]
    ver = a[a.index("--ver") + 1] if "--ver" in a else None
    ks = kills(a[0], ver=ver)
    print(f"{len(ks)} kills en: {', '.join(f'{t:.1f}' for t in ks)}")
