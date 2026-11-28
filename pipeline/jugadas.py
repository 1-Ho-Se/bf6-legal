"""Edita SOLO las jugadas que Juanjo apunta en jugadas.txt (carpeta de grabaciones sin editar).

Uso:  python jugadas.py                     edita todas las jugadas del txt
      python jugadas.py --prueba            edita en _pipeline/trabajo/prueba_jugadas, NO toca el txt ni borra nada
      python jugadas.py --solo 12.34.58     solo los bloques cuyo video contenga ese texto (se puede repetir)
      python jugadas.py --test              comprueba el lector del txt (sin Gemini ni ffmpeg)

Formato de jugadas.txt (las rutas pueden ir completas y entre comillas):
    ["D:\\...\\Battlefield 6 2026.11.28 - 08.42.58.02.DVR.mp4"]
    02:03-02:29                  una jugada
    02:11-02:29 # Quad-kill      jugada DENTRO de otra: se pone al inicio de esa otra (gancho / loop)
    00:35-00:54 *                * = mejor jugada: abre el recopilatorio y se guarda en "Mejores jugadas"
    ["clip_1.mp4"] + ["clip_2.mp4"]
    02:02-02:30 + 00:00-00:09    racha guardada en dos clips: un tramo por clip (lo repetido se quita solo)
    02:21-02:30 + 00:04          "00:04" en el 2o clip = desde el principio hasta 00:04
    02:21-02:30 *                un solo tramo en un bloque de dos clips = es del 1er clip

Por cada jugada:
 1. Corta el tramo a calidad completa.
 2. Gemini lo mira (1 peticion): lo describe y cuenta las bajas con un recuadro del centro de la pantalla
    (hit marker naranja = baja, mas los mensajes de racha).
 3. Si tiene una jugada dentro, la pone al inicio (asi el video hace loop).
 4. Lo guarda en carpeta_clips_propios ("5 killstreak.mp4") y la ficha en trabajo/analisis_clips.json.
    Las jugadas con * tambien se guardan sueltas en carpeta_clips_propios/Mejores jugadas.
 5. Quita sus lineas del txt. Cuando una grabacion ya no tiene jugadas, va a la papelera.
Las grabaciones que no estan en el txt no se tocan.
"""
import json, os, re, shutil, subprocess, sys, time
from pathlib import Path
import numpy as np

BASE = Path(__file__).resolve().parent
_NW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CENTRO = "crop=iw*0.40:ih*0.50:iw*0.30:ih*0.25"   # mira + hit marker + mensajes de racha
FPS_CENTRO = 3      # el hit marker naranja dura poco: 3 fotogramas/s para no perderlo
FPS_TODO = 1
MEJORES = "Mejores jugadas"
HUECO = 8.0                  # si entre dos kills pasa mas que esto, el hueco se acelera o se corta
TRAS, ANTES = 2.0, 3.0       # se deja normal: 2 s tras un kill y 3 s antes del siguiente
X = 4                        # velocidad del hueco
MAX_RAPIDO = 3.0             # si el hueco acelerado aun dura mas que esto, se corta
T = r"\d+(?::\d+){1,2}(?:\.\d+)?"


# ---------- jugadas.txt ----------
def seg(t):
    p = [float(x) for x in t.strip().split(":")]
    return sum(v * 60 ** i for i, v in enumerate(reversed(p)))


def nombre_video(v):
    v = re.split(r"[\\/]", v.strip().strip('"').strip("'").strip())[-1]
    return v if v.lower().endswith(".mp4") else v + ".mp4"


def leer(txt):
    """-> [{"videos", "texto", "jugadas": [{"partes": [(n_video, ini, fin|None)], "mejor", "nota", "texto"}]}]
    fin None = hasta el final de ese video."""
    bloques, b = [], None
    for i, l in enumerate(txt.splitlines()):
        cuerpo, _, nota = l.partition("#")
        cuerpo = cuerpo.strip()
        if not cuerpo:
            continue
        if cuerpo.startswith("["):
            items = re.findall(r"\[([^\]]*)\]", cuerpo)
            vids = items[0].split("+") if len(items) == 1 else items
            b = {"videos": [nombre_video(v) for v in vids if v.strip()], "jugadas": [], "texto": l}
            bloques.append(b); continue
        mejor = cuerpo.endswith("*")
        cuerpo = cuerpo.rstrip("*").strip()
        tramos = [t.strip() for t in cuerpo.split("+")]
        if b is None or not tramos or not all(re.fullmatch(rf"{T}(\s*-\s*{T})?", t) for t in tramos):
            raise ValueError(f"Linea {i + 1} de jugadas.txt no se entiende: {l!r}")
        nv = len(b["videos"])
        if len(tramos) > nv:
            raise ValueError(f"Linea {i + 1}: hay mas tramos que videos en el bloque: {l!r}")
        partes = []
        for k, t in enumerate(tramos):
            if "-" in t:
                a, c = (seg(x) for x in t.split("-"))
            elif k == 0:
                a, c = seg(t), None            # desde ahi hasta el final del clip
            else:
                a, c = 0.0, seg(t)             # desde el principio del clip hasta ahi
            partes.append([k, a, c])
        if len(tramos) == 1 and nv > 1 and partes[0][2] is not None and partes[0][2] < partes[0][1]:
            # formato antiguo "02:10-00:08": empieza en el 1er clip y acaba en el ultimo
            a, c = partes[0][1], partes[0][2]
            partes = [[0, a, None]] + [[k, 0.0, None] for k in range(1, nv - 1)] + [[nv - 1, 0.0, c]]
        for _, a, c in partes:
            if c is not None and c <= a:
                raise ValueError(f"Linea {i + 1}: el final va antes del inicio: {l!r}")
        b["jugadas"].append({"partes": [tuple(p) for p in partes], "mejor": mejor, "nota": nota.strip(), "texto": l})
    for b in bloques:
        enlazar(b)
    return bloques


def dentro(x, y):
    """x (un solo tramo) cabe dentro de algun tramo de y."""
    if len(x["partes"]) != 1 or x is y:
        return False
    v, a, c = x["partes"][0]
    inf = float("inf")
    return any(v == w and b <= a and (c if c is not None else inf) <= (d if d is not None else inf)
               for w, b, d in y["partes"])


def largo(j):
    return sum((c if c is not None else 1e6) - a for _, a, c in j["partes"])


def enlazar(b):
    """Una jugada dentro de otra = gancho de esa otra (va al inicio). Se queda con la mas corta que la contiene."""
    for j in b["jugadas"]:
        padres = [p for p in b["jugadas"] if dentro(j, p) and largo(p) > largo(j)]
        j["padre"] = min(padres, key=largo) if padres else None
    for j in b["jugadas"]:
        j["ganchos"] = [g for g in b["jugadas"] if g.get("padre") is j]


def quitar_lineas(ruta, textos):
    """Borra esas lineas del txt. Busca por el texto: no importa si Juanjo cambio el txt mientras tanto."""
    raw = ruta.read_text(encoding="utf-8-sig")
    lineas = raw.splitlines()
    for t in textos:
        if t in lineas:
            lineas.remove(t)
    ruta.write_text(("\r\n" if "\r\n" in raw else "\n").join(lineas) + "\n", encoding="utf-8")


# ---------- video ----------
def duracion(p):
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                capture_output=True, text=True, creationflags=_NW).stdout)


def audio(p, ss=None, t=None, sr=4000):
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{ss:.3f}"] if ss else []) + ["-i", str(p)] + \
          (["-t", f"{t:.3f}"] if t else []) + ["-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, creationflags=_NW).stdout, np.int16).astype(np.float32)


def solape(a, b, sr=4000):
    """Segundos del principio de b que ya estan al final de a (por el audio). 0 si no se repite nada."""
    da = duracion(a)
    cola = audio(a, max(0, da - 40), 40, sr)
    cabeza = audio(b, None, 3, sr)
    if len(cabeza) < sr or len(cola) < len(cabeza) or cabeza.std() < 1:
        return 0.0
    n, k = len(cola), len(cabeza)
    L = 1 << int(np.ceil(np.log2(n + k)))
    c = np.fft.irfft(np.fft.rfft(cola, L) * np.conj(np.fft.rfft(cabeza, L)), L)[: n - k + 1]
    e = np.sqrt(np.convolve(cola ** 2, np.ones(k), "valid"))
    r = c / (e * np.linalg.norm(cabeza) + 1e-9)
    j = int(np.argmax(r))
    if r[j] < 0.6:
        return 0.0
    return round((n - j) / sr, 2)     # b empieza j muestras dentro de la cola -> lo repetido son (n - j)


def trozos(rutas, partes):
    """[(n_video, ini, fin|None)] -> [(ruta, desde, hasta)]. Si un tramo llega al final de su clip y el
    siguiente es otro clip, se salta lo que ese otro clip repite."""
    res, prev = [], None
    for v, a, c in partes:
        r = rutas[v]
        d = duracion(r)
        if prev is not None and prev[0] != r and prev[2] >= duracion(prev[0]) - 0.5:
            a = max(a, solape(prev[0], r))
        c = d if c is None else min(c, d)
        if c > a:
            res.append((r, a, c)); prev = (r, a, c)
    return res


def render(partes, dst):
    ent, fil = [], ""
    for i, (src, a, b, *v) in enumerate(partes):
        v = v[0] if v else 1
        ent += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src)]
        tempo = "".join(f",atempo={t}" for t in ([2, 2] if v == 4 else [v] if v > 1 else []))
        fil += f"[{i}:v]setpts=(PTS-STARTPTS)/{v}[v{i}];[{i}:a]asetpts=PTS-STARTPTS{tempo}[a{i}];"
    fil += "".join(f"[v{i}][a{i}]" for i in range(len(partes))) + f"concat=n={len(partes)}:v=1:a=1[v][a]"
    error = ""
    for enc in (["-c:v", "h264_nvenc", "-preset", "p7", "-rc", "vbr", "-cq", "16", "-b:v", "0"],
                ["-c:v", "libx264", "-preset", "slow", "-crf", "16"]):
        r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *ent, "-filter_complex", fil,
                            "-map", "[v]", "-map", "[a]", *enc, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                            str(dst)], capture_output=True, text=True, creationflags=_NW)
        if r.returncode == 0:
            return
        error = r.stderr
    raise RuntimeError("ffmpeg no pudo cortar la jugada: " + error[-300:])


def proxy(src, dst, vf):
    for enc in (["-c:v", "h264_nvenc", "-cq", "30"], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "28"]):
        r = subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-an", *enc,
                            str(dst)], capture_output=True, creationflags=_NW)
        if r.returncode == 0:
            return
    raise RuntimeError("ffmpeg no pudo preparar la copia para Gemini")


def papelera(p):
    """A la papelera de Windows (se puede recuperar), no borrado definitivo."""
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic;[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
          f"'{str(p).replace(chr(39), chr(39) * 2)}','OnlyErrorDialogs','SendToRecycleBin')")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, creationflags=_NW)
    if r.returncode or Path(p).exists():
        raise RuntimeError(f"No pude mandar a la papelera {Path(p).name}: {r.stderr[-200:]}")


# ---------- Gemini ----------
PROMPT = """You get 2 videos of the SAME Battlefield 6 play (first person, no commentary).
Video 1: the whole screen at low quality. Use it to describe the play.
Video 2: a tight crop of the CENTER of the screen (crosshair). Use it to COUNT KILLS:
every time a shot hits an enemy a hit marker appears around the crosshair; when that hit marker turns ORANGE
it is a KILL. On-screen streak/multikill messages near the center also confirm kills.
Count each orange hit marker once (it may stay visible for a few frames).
The player's note (a hint, may be empty): "{nota}".
Return:
- bajas: number of kills (orange hit markers) in video 2.
- kills_s: the second of video 2 where each orange hit marker (kill) appears, in order, one number per kill.
- tipo: killstreak = many kills in a row without dying; multikill = several kills in a few seconds; squad_wipe =
  kills a whole enemy squad; sniper = mostly sniper kills at range; objetivo = capturing/defending a point;
  clutch = alone against several and wins; vehiculo = most kills from/against vehicles; otro = anything else.
- arma: weapon class used for most kills. ambiente: what the map area looks like.
- ritmo and espectacular: 1-10, be strict (5 = average). inicio_fuerte: action in the first 2 seconds.
- accion_empieza_s: second where the first real action starts.
- resumen: one short English sentence describing the play."""


def describir(clip, nota):
    import analizar as A
    from google import genai
    from google.genai import types
    esquema = dict(A.ESQUEMA)
    esquema["properties"] = {k: v for k, v in A.ESQUEMA["properties"].items() if k != "clip"}
    esquema["properties"]["kills_s"] = {"type": "array", "items": {"type": "number"}}
    esquema["required"] = [k for k in A.ESQUEMA["required"] if k != "clip"] + ["kills_s"]
    tmp = A.TMP; tmp.mkdir(parents=True, exist_ok=True)
    p1, p2 = tmp / "jug_todo.mp4", tmp / "jug_centro.mp4"
    proxy(clip, p1, "scale=-2:540,fps=5")
    proxy(clip, p2, f"{CENTRO},scale=-2:576,fps={FPS_CENTRO * 2}")
    cli = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    A.MODELO = A.MODELO or A.elegir_modelo(cli)
    subidos = []
    try:
        for p in (p1, p2):
            f = cli.files.upload(file=str(p))
            while f.state.name == "PROCESSING":
                time.sleep(3); f = cli.files.get(name=f.name)
            subidos.append(f)
        partes = [PROMPT.format(nota=nota), "Video 1 (whole screen):",
                  types.Part(file_data=types.FileData(file_uri=subidos[0].uri, mime_type=subidos[0].mime_type),
                             video_metadata=types.VideoMetadata(fps=FPS_TODO)),
                  "Video 2 (center crop):",
                  types.Part(file_data=types.FileData(file_uri=subidos[1].uri, mime_type=subidos[1].mime_type),
                             video_metadata=types.VideoMetadata(fps=FPS_CENTRO))]
        flash = sorted((n for m in cli.models.list() if re.fullmatch(r"gemini-[\d.]+-flash", n := m.name.split("/")[-1])),
                       key=lambda n: float(n.split("-")[1]), reverse=True)[:3]
        candidatos, r, modelo = [A.MODELO] + [n for n in flash if n != A.MODELO], None, None
        for ronda in range(2):
            for modelo in list(candidatos):
                try:
                    A.apuntar(modelo)
                    r = cli.models.generate_content(model=modelo, contents=partes, config=types.GenerateContentConfig(
                        response_mime_type="application/json", response_schema=esquema, temperature=0))
                    break
                except Exception as e:
                    if "429" in str(e) and "PerDay" in str(e): candidatos.remove(modelo)
                    elif "503" not in str(e) and "429" not in str(e): raise
                    print(f"  ({modelo}: {'sin cupo hoy' if 'PerDay' in str(e) else 'saturado'})", flush=True)
            if r or not candidatos: break
            print("  (todos saturados, espero 5 min)", flush=True); time.sleep(300)
        if r is None:
            raise RuntimeError("429 PerDay: sin cupo" if not candidatos else "503 UNAVAILABLE: Gemini saturado")
        if r.usage_metadata: print(f"  ({A.apuntar(modelo, r.usage_metadata):,} tokens)")
        return json.loads(r.text) | {"modelo": modelo}
    finally:
        for f in subidos:
            try: cli.files.delete(name=f.name)
            except Exception: pass
        p1.unlink(missing_ok=True); p2.unlink(missing_ok=True)


def nombre_clip(d):
    n = d.get("bajas", 0)
    return {"killstreak": f"{n} killstreak", "multikill": f"{n} kills multikill", "squad_wipe": f"squad wipe {n} kills",
            "sniper": f"{n} snipes", "clutch": f"{n} kills clutch", "objetivo": f"{n} kills on the objective",
            "vehiculo": f"{n} kills vehicle"}.get(d.get("tipo"), f"{n} kills")


def sin_huecos(kills, dur):
    """Tramos [(ini, fin, velocidad)] del clip: los huecos largos entre kills van a x4 o se cortan."""
    ks = sorted(k for k in kills if 0 <= k <= dur)
    segs, ini = [], 0.0
    for a, b in zip(ks, ks[1:]):
        if b - a <= HUECO:
            continue
        h0, h1 = a + TRAS, b - ANTES
        segs.append((ini, h0, 1))
        if (h1 - h0) / X <= MAX_RAPIDO:
            segs.append((h0, h1, X))
        ini = h1
    segs.append((ini, dur, 1))
    return segs


def libre(carpeta, base):
    dst, n = carpeta / f"{base}.mp4", 2
    while dst.exists():
        dst = carpeta / f"{base} {n}.mp4"; n += 1
    return dst


def texto_tramo(j):
    return " + ".join(f"{a:.0f}-{'fin' if c is None else f'{c:.0f}'}" for _, a, c in j["partes"])


# ---------- principal ----------
def buscar_txt(raiz):
    for p in [raiz / "jugadas.txt", *sorted(raiz.glob("*/jugadas.txt"))]:
        if p.exists():
            return p
    return None


def main():
    args = sys.argv[1:]
    if args == ["--test"]:
        return test()
    prueba = "--prueba" in args
    solo = [args[k + 1] for k, a in enumerate(args) if a == "--solo" and k + 1 < len(args)]
    import analizar as A   # carga config y la clave de Gemini
    raiz = Path(A.cfg["carpeta_grabaciones"])
    txt = buscar_txt(raiz)
    if not txt:
        return print(f"No hay jugadas.txt en {raiz}. Nada que editar.")
    destino = A.TRABAJO / "prueba_jugadas" if prueba else Path(A.cfg["carpeta_clips_propios"])
    mejores = destino / MEJORES
    mejores.mkdir(parents=True, exist_ok=True)
    f_fichas = destino / "fichas_prueba.json" if prueba else A.SALIDA
    f_mejor = destino / "mejor_jugada_prueba.json" if prueba else A.TRABAJO / "mejor_jugada.json"
    fichas = json.loads(f_fichas.read_text(encoding="utf-8")) if f_fichas.exists() else {}
    mj = json.loads(f_mejor.read_text(encoding="utf-8")) if f_mejor.exists() else {}
    bloques = leer(txt.read_text(encoding="utf-8-sig"))
    if solo:
        bloques = [b for b in bloques if any(s in v for s in solo for v in b["videos"])]
    total = sum(1 for b in bloques for j in b["jugadas"] if not j["padre"])
    print(f"{txt}\n{total} clips en {len(bloques)} bloques." + ("  (PRUEBA: no se toca el txt ni se borra nada)" if prueba else ""))
    hechas, k = 0, 0
    for b in bloques:
        rutas = []
        for v in b["videos"]:
            r = next(iter(raiz.rglob(v)), None)
            if r is None:
                print(f"\n[{v}] no encontrado en {raiz}: salto este bloque."); break
            rutas.append(r)
        else:
            for j in [j for j in b["jugadas"] if not j["padre"]]:
                k += 1
                print(f"\n[{k}/{total}] {' + '.join(v[-30:] for v in b['videos'])}  {texto_tramo(j)}"
                      + (" *" if j["mejor"] else "") + (f"  # {j['nota']}" if j["nota"] else ""))
                tmp = destino / f"_cortando_{os.getpid()}.mp4"
                try:
                    partes = trozos(rutas, j["partes"])
                    if len(partes) > 1:
                        print("  Uno: " + " + ".join(f"...{p.name[-22:-8]} {a:.1f}-{c:.1f}" for p, a, c in partes))
                    render(partes, tmp)
                    d = describir(tmp, j["nota"])
                    segs = sin_huecos(d.get("kills_s") or [], duracion(tmp))
                    if len(segs) > 1:
                        print("  Huecos: " + ", ".join(f"{a:.0f}-{b:.0f}" + (f" x{v}" if v > 1 else "") for a, b, v in segs))
                    cuerpo = [(tmp, a, b, v) for a, b, v in segs]
                    gancho = [trozos(rutas, g["partes"]) for g in j["ganchos"]]
                    # si la jugada de dentro ya esta al principio (menos de 4 s), no se repite
                    delante = [p for g, p in zip(j["ganchos"], gancho)
                               if not (g["partes"][0][0] == j["partes"][0][0] and g["partes"][0][1] - j["partes"][0][1] < 4)]
                    dst = libre(destino, nombre_clip(d))
                    if delante or len(segs) > 1:   # la jugada de dentro va al inicio: el video hace loop
                        g_s = sum(c - a for p in delante for _, a, c in p)
                        render([t for p in delante for t in p] + cuerpo, dst)
                        tmp.unlink(missing_ok=True)
                    if delante:
                        d["accion_empieza_s"] = 0
                        mj[dst.name] = {"mejor_jugada_s": [0, round(g_s, 2)], "motivo": "gancho de jugadas.txt",
                                        "modelo": "jugadas.txt"}
                        print(f"  Gancho al inicio: {g_s:.1f} s")
                    if tmp.exists():
                        tmp.rename(dst)
                except Exception as e:
                    tmp.unlink(missing_ok=True)
                    if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                        print("Se acabo el cupo de Gemini por hoy. Relanza manana y sigue donde lo dejo.")
                        return A.mostrar_consumo("jugadas")
                    print(f"  ERROR: {str(e)[:250]}"); continue
                fichas[dst.name] = d | {"mejor": j["mejor"], "nota": j["nota"], "origen": b["videos"],
                                        "tramo": texto_tramo(j)}
                f_fichas.write_text(json.dumps(fichas, ensure_ascii=False, indent=1), encoding="utf-8")
                f_mejor.write_text(json.dumps(mj, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"  Listo: {dst.name} ({duracion(dst):.1f} s) - {d['tipo']}, {d['arma']}, {d['bajas']} bajas")
                # jugadas con *: tambien sueltas en "Mejores jugadas"
                for x, p in ([(j, partes)] if j["mejor"] else []) + [(g, gp) for g, gp in zip(j["ganchos"], gancho) if g["mejor"]]:
                    m = libre(mejores, (x["nota"] or f"mejor {dst.stem}").replace("/", "-").strip()[:60])
                    if x is j: shutil.copy2(dst, m)
                    else: render(p, m)
                    print(f"  Mejor jugada guardada: {MEJORES}\\{m.name}")
                hechas += 1
                if not prueba:
                    b["jugadas"] = [o for o in b["jugadas"] if o is not j and o not in j["ganchos"]]
                    quitar_lineas(txt, [j["texto"]] + [g["texto"] for g in j["ganchos"]] + ([b["texto"]] if not b["jugadas"] else []))
                time.sleep(7)   # <= 10 peticiones por minuto
            if not prueba and not b["jugadas"]:
                quedan = {v for o in bloques if o is not b and o["jugadas"] for v in o["videos"]}
                for r in rutas:
                    if r.name not in quedan and r.exists():
                        papelera(r); print(f"  Grabacion a la papelera: {r.name}")
    print(f"\n{hechas} clips editados en {destino}.")
    A.mostrar_consumo("jugadas")


def test():
    t = """# notas
["D:\\BF6 Unedited\\Battlefield 6\\a.mp4"] + ["D:\\BF6 Unedited\\Battlefield 6\\b.mp4"]
02:02-02:30 + 00:00 - 00:09
02:21-02:30 *

["c.mp4"]
01:34-02:30
02:25-02:30 # Double-kill (loop)
[d + e]
02:21-02:30 + 00:04 *
02:10-00:08
"""
    b = leer(t)
    assert b[0]["videos"] == ["a.mp4", "b.mp4"]
    j0, j1 = b[0]["jugadas"]
    assert j0["partes"] == [(0, 122, 150), (1, 0, 9)] and j1["partes"] == [(0, 141, 150)] and j1["mejor"]
    assert j1["padre"] is j0 and j0["ganchos"] == [j1] and j0["padre"] is None
    c0, c1 = b[1]["jugadas"]
    assert c1["padre"] is c0 and c1["nota"] == "Double-kill (loop)" and not c1["mejor"]
    d0, d1 = b[2]["jugadas"]
    assert b[2]["videos"] == ["d.mp4", "e.mp4"] and d0["partes"] == [(0, 141, 150), (1, 0, 4)] and d0["mejor"]
    assert d1["partes"] == [(0, 130, None), (1, 0, 8)] and d1["padre"] is None
    try: leer("[x.mp4]\n00:20-00:10"); raise SystemExit("deberia fallar")
    except ValueError: pass
    assert sin_huecos([5, 7, 30], 40) == [(0.0, 9, 1), (27, 40, 1)]          # hueco largo: se corta
    assert sin_huecos([5, 17], 20) == [(0.0, 7, 1), (7, 14, X), (14, 20, 1)]   # hueco medio: x4
    print("test ok")


if __name__ == "__main__":
    main()
