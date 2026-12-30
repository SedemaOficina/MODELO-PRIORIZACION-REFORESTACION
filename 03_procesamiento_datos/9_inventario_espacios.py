# -*- coding: utf-8 -*-
"""Espacios para plantar: cepas vacantes, tocones y árboles muertos del inventario de arbolado (CIGA-UNAM).

Es una capa de oportunidad ENCIMA del modelo de priorización: no cambia ninguna prioridad, cifra, lista ni descarga. Cada punto se
asigna al frente de manzana más cercano (a DIST m o menos) de los datos publicados (02_fuente/datos/data.bin), para heredar calle,
colonia, alcaldía y prioridad. Los árboles vivos no se publican: solo cuentan para los registros del inventario en cada alcaldía.
Para el Gobierno Central (v1.24), cada punto cuenta además para una parte de vialidad primaria (vp.bin):
  · por su frente: el punto asignado a un frente de manzana a cargo del Gobierno Central cuenta para la parte de vialidad de ese frente;
  · camellón: el punto que quedó sin frente (a más de DIST m de todos) cuenta para la parte cuyo eje esté a DIST_VP m o menos, la más
    cercana. Los puntos asignados a frentes de las alcaldías no se mueven.

Insumo (no se copia al repositorio; solo se lee): el inventario del CIGA-UNAM en GeoPackage (.gpkg, o el .zip en que se descarga), capa
  arbolado_cdmx, con las columnas id, idc, registro, cve_alcaldia (siglas), lat, lng y excluir (los marcados no se usan).
  Un GeoPackage es una base SQLite: el .zip se descomprime en una carpeta temporal (1.3 GB) que se quita sola.
Ruta: variable de entorno INVENTARIO_ARBOLADO; por omisión, la copia de la carpeta hermana
  ../adopta-un-arbol/00_insumos/arbolado/total.gpkg.zip
El corte se toma de INVENTARIO_CORTE (por omisión CORTE, abajo): se muestra en la herramienta.

Sale en 02_fuente/datos/inventario/ (construir.py lo publica en docs/datos/inventario/):
  inv_<clave de alcaldía>.bin   puntos de cada alcaldía (la alcaldía es la que contiene el punto, como el fondo propio): gzip de
                                enteros variables con signo en zigzag (el mismo formato de datos/fondo/):
                                  FORMATO, n, y por punto (ordenados por clave del inventario):
                                  dx, dy      coordenadas en 1/ESCALA de grado, en diferencias respecto al punto anterior
                                  tipo        0 cepa vacante, 1 tocón, 2 árbol muerto
                                  dfr         frente asignado + 1 (0 = sin frente a DIST m), en diferencias
                                  dpre, duga, dnum   clave del inventario AAA-000-00000 (letras como número en base 26, uga y
                                              consecutivo), en diferencias
                                  vp          (formato 2, desde la v1.24) parte de vialidad primaria + 1 de un punto del camellón
                                              (sin frente y a DIST_VP m o menos del eje de la parte); 0 en los demás. No va en diferencias
                                (el formato 1, hasta la v1.23, no traía vp)
  espacios_frentes.bin          para el filtro «Espacio» y el orden «más cepas vacantes» de «Dónde empezar»: cuántos puntos de cada
                                tipo tiene asignados cada frente de manzana (todos los frentes). Mismo formato: FORMATO_FR (2), n (frentes
                                con al menos un punto) y, por frente, en orden de índice:
                                  dfr         índice del frente en data.bin, en diferencias respecto al anterior (el primero, respecto a -1)
                                  cv, to, am  puntos asignados de cada tipo: cepas vacantes, tocones y árboles muertos (al menos uno > 0)
                                (el formato 1, hasta la v1.22, traía solo los tipos en bits)
  espacios_vp.bin               para el filtro «Espacio» y el orden «más cepas vacantes» del Gobierno Central (v1.24): cuántos puntos de
                                cada tipo cuentan para cada parte de vialidad primaria (por su frente o en el camellón). Mismo formato:
                                FORMATO_VP (1), n (partes con al menos un punto) y, por parte, en orden de índice:
                                  dvp         índice de la parte en vp.bin, en diferencias respecto a la anterior (la primera, respecto a -1)
                                  cv, to, am  puntos de cada tipo (al menos uno > 0)
  SUMAS.json                    SHA-256 de cada archivo (construir.py los compara)
  RESUMEN.json                  corte, cifras de control (puntos por tipo y alcaldía; las revisa verificar_datos.py), registros del
                                inventario por alcaldía (árboles vivos incluidos), distancias y la huella del
                                contenido de data.bin con que se asignaron los frentes (si data.bin cambia, hay que volver a correr esto);
                                en «frentes_con_espacio», las cifras de control de espacios_frentes.bin (frentes con cada tipo, en total
                                y a cargo de las alcaldías, y puntos de cada tipo asignados a frentes, en total y a cargo de las alcaldías);
                                en «vialidades_con_espacio», las de espacios_vp.bin (partes con cada tipo, puntos de cada tipo, por su
                                frente y en el camellón, y cuántos de los puntos sin frente se recuperaron por el camellón). Guarda
                                también la huella de vp.bin («vp_sha256»): si cambia, hay que volver a correr esto

Cuando llegue otra entrega: reemplazar el archivo (mismo nombre o ruta en INVENTARIO_ARBOLADO), ajustar INVENTARIO_CORTE,
correr este script, luego python 03_procesamiento_datos/verificar_datos.py y python 02_fuente/construir.py.
Requiere numpy y shapely 2 (requirements.txt). Uso: python 03_procesamiento_datos/9_inventario_espacios.py
"""
import contextlib
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile

import numpy as np
import shapely
from shapely import LineString, Polygon, STRtree

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
DATOS = os.path.join(RAIZ, '02_fuente', 'datos')
SALIDA = os.path.join(DATOS, 'inventario')
INV_OMISION = os.path.join(os.path.dirname(RAIZ), 'adopta-un-arbol', '00_insumos', 'arbolado', 'total.gpkg.zip')
INV_RUTA = os.environ.get('INVENTARIO_ARBOLADO') or INV_OMISION
CAPA = 'arbolado_cdmx'
COLUMNAS = ('id', 'idc', 'registro', 'cve_alcaldia', 'lat', 'lng', 'excluir')
CORTE = os.environ.get('INVENTARIO_CORTE') or '11 de diciembre de 2026'
FUENTE = 'Inventario de arbolado de la Ciudad de México (CIGA-UNAM © 2026)'
FORMATO = 2                       # inv_<cve>.bin: 2 desde la v1.24 (trae la parte de vialidad de los puntos del camellón)
FORMATO_FR = 2                   # espacios_frentes.bin: puntos por tipo de cada frente (1, hasta la v1.22: solo los tipos en bits)
ARCHIVO_FR = 'espacios_frentes.bin'
FORMATO_VP = 1                    # espacios_vp.bin: puntos por tipo de cada parte de vialidad primaria
ARCHIVO_VP = 'espacios_vp.bin'
DIST = 20.0                       # metros: más lejos, el punto queda sin frente
DIST_VP = 25.0                    # metros: un punto sin frente a esta distancia o menos del eje de una vialidad primaria es del camellón
CAMPOS_VP = 11                    # vp.bin: nomenclatura, nombre, tipo, carriles, circulación, texto de alcaldía, alcaldía, prioridad, longitud, clave, registro
ESCALA = 200_000                  # 1/200,000 de grado ≈ 0.55 m (la misma de datos/fondo/; INV_ESCALA en 05_inventario.js)
Q = 100000.0                      # coordenadas de data.bin en 1/100,000 de grado (CONTRATO_DE_DATOS.md)
KX, KY = 111320 * np.cos(np.radians(19.4)), 110540.0   # metros por grado en la CDMX (los de 8_asignar_sin_colonia.py)
CAMPOS = 8                        # alcaldía, prioridad, nombre, tipo, colonia, longitud, banderas, vp+1
PRIO_MIN = 2                      # «prioritario» = Muy Alta, Alta y Media (PRIO_MIN en 02_fuente/js/01_utilidades.js)
TIPOS = {'Cepa Vacante': 0, 'Tocón': 1, 'Árbol Muerto': 2}
NOMBRE_TIPO = ['Cepa vacante', 'Tocón', 'Árbol muerto']
VIVO = 'Árbol'
CLAVE = re.compile(r'([A-Z]{3})-(\d{3})-(\d{5})$')
# siglas de alcaldía del inventario → clave INEGI
SIGLAS = {'AZC': '002', 'COY': '003', 'CUJ': '004', 'GAM': '005', 'IZC': '006', 'IZP': '007', 'MAC': '008', 'MLP': '009', 'AOB': '010',
          'TLH': '011', 'TLP': '012', 'XOC': '013', 'BJU': '014', 'CUH': '015', 'MIH': '016', 'VCA': '017'}


def alto(msg):
    print('ERROR: ' + msg + '\nNo se escribió nada.')
    sys.exit(1)


def lee_enteros(b):
    out, v, sh = [], 0, 0
    for c in b:
        v |= (c & 0x7f) << sh
        if c & 0x80:
            sh += 7
            continue
        out.append(v >> 1 if not v & 1 else -((v + 1) >> 1))
        v = sh = 0
    return out


class Escritor:
    def __init__(self):
        self.b = bytearray()

    def v(self, n):
        n = 2 * n if n >= 0 else -2 * n - 1
        while True:
            c = n & 0x7f
            n >>= 7
            if n:
                self.b.append(c | 0x80)
            else:
                self.b.append(c)
                return

    def guarda(self, nombre):
        datos = gzip.compress(bytes(self.b), 9, mtime=0)
        return nombre, datos



def lee_inventario(ruta):
    """Los registros de la capa (tuplas en el orden de COLUMNAS), por clave. Lee el .gpkg o el .zip que lo trae."""
    with tempfile.TemporaryDirectory() as tmp:
        gpkg = ruta
        if zipfile.is_zipfile(ruta):
            with zipfile.ZipFile(ruta) as z:
                capas = [n for n in z.namelist() if n.lower().endswith('.gpkg') and not n.startswith('__MACOSX')]
                if len(capas) != 1:
                    alto('se esperaba un GeoPackage en %s y hay %d.' % (os.path.basename(ruta), len(capas)))
                gpkg = os.path.join(tmp, 'inventario.gpkg')
                with z.open(capas[0]) as de, open(gpkg, 'wb') as a:
                    shutil.copyfileobj(de, a, 1 << 22)
        with contextlib.closing(sqlite3.connect(gpkg)) as con:
            hay = {c[1] for c in con.execute('PRAGMA table_info("%s")' % CAPA)}
            faltan = set(COLUMNAS) - hay
            if faltan:
                alto('la capa %s no trae las columnas %s (trae: %s).' % (CAPA, ', '.join(sorted(faltan)), ', '.join(sorted(hay)) or 'nada'))
            return con.execute('SELECT %s FROM "%s" ORDER BY idc' % (', '.join(COLUMNAS), CAPA)).fetchall()


letras_num = lambda s: (ord(s[0]) - 65) * 676 + (ord(s[1]) - 65) * 26 + (ord(s[2]) - 65)

# ---------- insumo ----------
if not os.path.isfile(INV_RUTA):
    alto('no se encontró el inventario de arbolado:\n  %s\nIndica su ruta en la variable de entorno INVENTARIO_ARBOLADO o ponlo en esa carpeta. '
         'El archivo no se copia al repositorio.' % INV_RUTA)
t0 = time.time()
print('inventario:', INV_RUTA)
h = hashlib.sha256()
with open(INV_RUTA, 'rb') as f:
    for bloque in iter(lambda: f.read(1 << 22), b''):
        h.update(bloque)
INV_SHA = h.hexdigest()

META = json.loads(gzip.decompress(open(os.path.join(DATOS, 'meta.bin'), 'rb').read()).decode('utf-8'))
assert set(SIGLAS.values()) == set(META['muns']), 'las siglas no cubren las 16 alcaldías'

puntos = []                       # (lon, lat, tipo, clave, alcaldía del inventario)
registros, por_tipo_inv, vistos = {}, {}, set()
duplicadas = excluidos = 0
for fid, idc, reg, siglas, lat, lon, excluir in lee_inventario(INV_RUTA):
    if excluir:
        excluidos += 1
        continue
    cve = SIGLAS.get(siglas)
    if cve is None:
        alto('alcaldía desconocida en el inventario: «%s» (registro id %s).' % (siglas, fid))
    registros[cve] = registros.get(cve, 0) + 1
    por_tipo_inv[reg] = por_tipo_inv.get(reg, 0) + 1
    if reg == VIVO:
        continue
    if reg not in TIPOS:
        alto('tipo de registro desconocido: «%s» (registro id %s). Se esperaban: %s, %s.' % (reg, fid, VIVO, ', '.join(TIPOS)))
    m = CLAVE.match(idc or '')
    if not m:
        alto('la clave «%s» no tiene la forma AAA-000-00000 (registro id %s): hay que ajustar el formato de la clave en este script.' % (idc, fid))
    clave = (letras_num(m.group(1)), int(m.group(2)), int(m.group(3)))
    if clave in vistos:
        duplicadas += 1
        continue
    vistos.add(clave)
    if lon is None or lat is None or not (-99.4 < lon < -98.9 and 19.0 < lat < 19.65):
        alto('el punto %s no tiene coordenadas o queda fuera de la Ciudad de México (%s, %s).' % (idc, lat, lon))
    puntos.append((lon, lat, TIPOS[reg], clave, cve))
if excluidos:
    print('AVISO: %d registros marcados para excluir por el CIGA-UNAM no se usan' % excluidos)
if not puntos:
    alto('el inventario no trae cepas vacantes, tocones ni árboles muertos.')
print('leído en %.0f s: %s registros; %s espacios (cepas, tocones y árboles muertos)%s'
      % (time.time() - t0, format(sum(registros.values()), ','), format(len(puntos), ','), '; %d claves repetidas se tomaron una vez' % duplicadas if duplicadas else ''))

# ---------- frentes de manzana de los datos publicados ----------
crudo = gzip.decompress(open(os.path.join(DATOS, 'data.bin'), 'rb').read())
FRENTES_SHA = hashlib.sha256(crudo).hexdigest()
crudo_vp = gzip.decompress(open(os.path.join(DATOS, 'vp.bin'), 'rb').read())
VP_SHA = hashlib.sha256(crudo_vp).hexdigest()
vals = lee_enteros(crudo)
n = vals[0]
p, x, y = 1, 0, 0
lineas, prio, mun_fr, gc_fr, vp_fr = [], np.zeros(n, np.int8), np.zeros(n, np.int16), np.zeros(n, np.int8), np.full(n, -1, np.int64)
for k in range(n):
    A = vals[p:p + CAMPOS]
    nv = vals[p + CAMPOS]
    d = np.array(vals[p + CAMPOS + 1:p + CAMPOS + 1 + 2 * nv]).reshape(-1, 2)
    xy = np.cumsum(d, axis=0) + [x, y]
    x, y = int(xy[-1, 0]), int(xy[-1, 1])
    lineas.append(LineString(xy / Q * [KX, KY]) if nv >= 2 else shapely.Point(xy[0] / Q * [KX, KY]))
    prio[k], mun_fr[k], gc_fr[k], vp_fr[k] = A[1], A[0], (A[6] >> 6) & 1, A[7] - 1   # bit 6: a cargo del Gobierno Central; A[7]: vialidad + 1
    p += CAMPOS + 1 + 2 * nv
assert p == len(vals) and n == META['N'], 'data.bin no se leyó completo'
arbol = STRtree(lineas)

# ---------- partes de vialidad primaria (vp.bin), para los puntos del Gobierno Central ----------
vals = lee_enteros(crudo_vp)
NV = vals[0]
p, x, y = 1, 0, 0
lineas_vp, nom_vp, tipo_vp, prio_vp = [], np.zeros(NV, np.int64), np.zeros(NV, np.int8), np.zeros(NV, np.int8)
for k in range(NV):
    A = vals[p:p + CAMPOS_VP]
    nv = vals[p + CAMPOS_VP]
    d = np.array(vals[p + CAMPOS_VP + 1:p + CAMPOS_VP + 1 + 2 * nv]).reshape(-1, 2)
    xy = np.cumsum(d, axis=0) + [x, y]
    x, y = int(xy[-1, 0]), int(xy[-1, 1])
    lineas_vp.append(LineString(xy / Q * [KX, KY]) if nv >= 2 else shapely.Point(xy[0] / Q * [KX, KY]))
    nom_vp[k], tipo_vp[k], prio_vp[k] = A[0], A[2], A[7]
    p += CAMPOS_VP + 1 + 2 * nv
assert p == len(vals) and NV == META['vp']['n'], 'vp.bin no se leyó completo'
assert vp_fr.max() < NV, 'un frente enlaza a una parte de vialidad que no existe'

# ---------- asignación: el frente más cercano, a DIST m o menos (índice espacial) ----------
P = np.array([(a, b) for a, b, *_ in puntos])
geo = shapely.points(P[:, 0] * KX, P[:, 1] * KY)
par, dist = arbol.query_nearest(geo, max_distance=DIST, return_distance=True, all_matches=False)
frente = np.full(len(puntos), -1, np.int64)
distancia = np.full(len(puntos), np.nan)
frente[par[0]] = par[1]
distancia[par[0]] = dist
# distancia al frente más cercano de los que quedaron sin frente (solo para el reporte)
sin = np.where(frente < 0)[0]
lejos = arbol.query_nearest(geo[sin], return_distance=True, all_matches=False)[1] if len(sin) else np.array([])
# camellón: los que quedaron sin frente, a la parte de vialidad primaria más cercana con su eje a DIST_VP m o menos
camellon = np.full(len(puntos), -1, np.int64)
dist_cam = np.full(len(puntos), np.nan)
if len(sin):
    par_vp, d_vp = STRtree(lineas_vp).query_nearest(geo[sin], max_distance=DIST_VP, return_distance=True, all_matches=False)
    camellon[sin[par_vp[0]]] = par_vp[1]
    dist_cam[sin[par_vp[0]]] = d_vp
# parte de vialidad primaria para la que cuenta cada punto: la de su frente, si el frente es del Gobierno Central, o la del camellón.
# Los puntos de los frentes de las alcaldías no cuentan para ninguna.
parte = np.full(len(puntos), -1, np.int64)
gc_pt = np.zeros(len(puntos), bool)
gc_pt[frente >= 0] = gc_fr[frente[frente >= 0]] == 1
parte[gc_pt] = vp_fr[frente[gc_pt]]
parte[camellon >= 0] = camellon[camellon >= 0]
gc_sin_parte = int((gc_pt & (parte < 0)).sum())   # en frentes del Gobierno Central sin parte de vialidad enlazada (no cuentan)

# ---------- alcaldía que contiene cada punto (la del archivo), como el fondo propio ----------
ALC = [(a['cve'], Polygon(np.array(a['rings'][0]) / Q)) for a in META['alc']]
t_alc = STRtree([pg for _, pg in ALC])
pt_grado = shapely.points(P[:, 0], P[:, 1])
dentro = t_alc.query(pt_grado, predicate='within')
alc_pt = np.full(len(puntos), -1, np.int64)
alc_pt[dentro[0]] = dentro[1]
for i in np.where(alc_pt < 0)[0]:
    alc_pt[i] = int(t_alc.nearest(pt_grado[i]))
cve_pt = [ALC[int(k)][0] for k in alc_pt]
distinta = sum(1 for i, pt in enumerate(puntos) if pt[4] != cve_pt[i])

# ---------- archivos por alcaldía ----------
archivos, control = {}, {}
for cve in META['muns']:
    idx = sorted((i for i in range(len(puntos)) if cve_pt[i] == cve), key=lambda i: puntos[i][3])
    e = Escritor()
    e.v(FORMATO)
    e.v(len(idx))
    X = Y = FR = PRE = UGA = NUM = 0
    cuenta = [0, 0, 0]
    for i in idx:
        lon, lat, tipo, (pre, uga, num), _ = puntos[i]
        qx, qy = int(round(lon * ESCALA)), int(round(lat * ESCALA))
        fr = int(frente[i]) + 1
        for v in (qx - X, qy - Y, tipo, fr - FR, pre - PRE, uga - UGA, num - NUM, int(camellon[i]) + 1):
            e.v(v)
        X, Y, FR, PRE, UGA, NUM = qx, qy, fr, pre, uga, num
        cuenta[tipo] += 1
    nombre, datos = e.guarda('inv_%s.bin' % cve)
    archivos[nombre] = datos
    control[cve] = cuenta

# ---------- puntos por tipo de cada frente (filtro «Espacio» y orden por cepas): un renglón por frente con al menos un punto ----------
cuenta_fr = {}
for i, pt in enumerate(puntos):
    f = int(frente[i])
    if f >= 0:
        cuenta_fr.setdefault(f, [0, 0, 0])[pt[2]] += 1
e = Escritor()
e.v(FORMATO_FR)
e.v(len(cuenta_fr))
anterior = -1
for f in sorted(cuenta_fr):
    e.v(f - anterior)
    for c in cuenta_fr[f]:
        e.v(c)
    anterior = f
nombre, datos = e.guarda(ARCHIVO_FR)
archivos[nombre] = datos
# ---------- puntos por tipo de cada parte de vialidad primaria (filtro «Espacio» y orden por cepas del Gobierno Central) ----------
cuenta_vp = {}
for i, pt in enumerate(puntos):
    v = int(parte[i])
    if v >= 0:
        cuenta_vp.setdefault(v, [0, 0, 0])[pt[2]] += 1
e = Escritor()
e.v(FORMATO_VP)
e.v(len(cuenta_vp))
anterior = -1
for v in sorted(cuenta_vp):
    e.v(v - anterior)
    for c in cuenta_vp[v]:
        e.v(c)
    anterior = v
nombre, datos = e.guarda(ARCHIVO_VP)
archivos[nombre] = datos
tipo_np = np.array([pt[2] for pt in puntos])
vp_tipo = [sum(1 for c in cuenta_vp.values() if c[t]) for t in range(3)]
vp_pts = [sum(c[t] for c in cuenta_vp.values()) for t in range(3)]
vp_por_frente = [int(((tipo_np == t) & gc_pt & (parte >= 0)).sum()) for t in range(3)]
vp_camellon = [int(((tipo_np == t) & (camellon >= 0)).sum()) for t in range(3)]
assert [a + b for a, b in zip(vp_por_frente, vp_camellon)] == vp_pts
recup = sum(vp_camellon)
fr_tipo = [sum(1 for c in cuenta_fr.values() if c[t]) for t in range(3)]
fr_tipo_alc = [sum(1 for f, c in cuenta_fr.items() if c[t] and not gc_fr[f]) for t in range(3)]
fr_alc = sum(1 for f in cuenta_fr if not gc_fr[f])
pt_tipo = [sum(c[t] for c in cuenta_fr.values()) for t in range(3)]                          # = puntos con frente de los inv_<cve>.bin
pt_tipo_alc = [sum(c[t] for f, c in cuenta_fr.items() if not gc_fr[f]) for t in range(3)]

# ---------- reporte ----------
nom = dict(zip(META['muns'], META['munNames']))
tipo_arr = np.array([pt[2] for pt in puntos])
con = frente >= 0
prio_pt = np.where(con, prio[np.maximum(frente, 0)], -1)
print('\nPuntos por tipo (de %s registros del inventario; %s árboles vivos no se publican):' % (format(sum(registros.values()), ','), format(por_tipo_inv.get(VIVO, 0), ',')))
for t, nt in enumerate(NOMBRE_TIPO):
    m = tipo_arr == t
    print('  %-14s %7s · con frente a ≤ %d m: %7s (%.1f %%) · en frentes prioritarios: %s'
          % (nt, format(int(m.sum()), ','), DIST, format(int((m & con).sum()), ','), 100 * (m & con).sum() / max(1, m.sum()), format(int((m & (prio_pt >= PRIO_MIN)).sum()), ',')))
print('  %-14s %7s · sin frente a ≤ %d m: %s (%.1f %%)' % ('total', format(len(puntos), ','), DIST, format(int((~con).sum()), ','), 100 * (~con).sum() / len(puntos)))
dd = distancia[con]
print('  distancia al frente asignado: mediana %.1f m · 75 %% a ≤ %.1f m · 90 %% a ≤ %.1f m' % tuple(np.percentile(dd, [50, 75, 90])))
if len(lejos):
    print('  los que quedaron sin frente están, en mediana, a %.0f m del frente más cercano' % np.median(lejos))
print('  puntos cuya alcaldía en el inventario no es la que los contiene: %d' % distinta)
print('\n%-24s %9s %7s %7s %7s %10s %7s' % ('Alcaldía', 'registros', 'cepas', 'tocones', 'muertos', 'sin frente', 'KB'))
filas = []
for cve in sorted(META['muns'], key=lambda c: nom[c]):
    m = np.array([c == cve for c in cve_pt])
    c = control[cve]
    kb = len(archivos['inv_%s.bin' % cve]) / 1024
    print('%-24s %9s %7s %7s %7s %10s %7.0f' % (nom[cve], format(registros.get(cve, 0), ','), format(c[0], ','), format(c[1], ','), format(c[2], ','), format(int((m & ~con).sum()), ','), kb))
total_bytes = sum(len(b) for b in archivos.values())
print('%-24s %9s %7s %7s %7s %10s %7.0f' % ('Total', format(sum(registros.values()), ','), *[format(sum(control[c][t] for c in control), ',') for t in range(3)], format(int((~con).sum()), ','), sum(len(b) for k, b in archivos.items() if k not in (ARCHIVO_FR, ARCHIVO_VP)) / 1024))
print('\nFiltro «Espacio» y orden por cepas (%s, %.1f KB): %s frentes con al menos un punto (%s a cargo de las alcaldías)'
      % (ARCHIVO_FR, len(archivos[ARCHIVO_FR]) / 1024, format(len(cuenta_fr), ','), format(fr_alc, ',')))
for t, nt in enumerate(NOMBRE_TIPO):
    print('  frentes con %-14s %7s · a cargo de las alcaldías: %7s · puntos: %7s (a cargo de las alcaldías: %7s)'
          % (nt.lower(), format(fr_tipo[t], ','), format(fr_tipo_alc[t], ','), format(pt_tipo[t], ','), format(pt_tipo_alc[t], ',')))
nom_av = META['vp']['nomenclat']
print('\nVialidades primarias del Gobierno Central (%s, %.1f KB): %s partes de %s con al menos un punto'
      % (ARCHIVO_VP, len(archivos[ARCHIVO_VP]) / 1024, format(len(cuenta_vp), ','), format(NV, ',')))
for t, nt in enumerate(NOMBRE_TIPO):
    print('  %-14s %6s puntos · por su frente: %6s · en el camellón (a ≤ %d m del eje): %5s · partes con %s: %5s'
          % (nt, format(vp_pts[t], ','), format(vp_por_frente[t], ','), DIST_VP, format(vp_camellon[t], ','), nt.lower(), format(vp_tipo[t], ',')))
print('  de los %s puntos sin frente a ≤ %d m, %s (%.1f %%) se recuperaron por el camellón; distancia al eje: mediana %.1f m'
      % (format(int((~con).sum()), ','), DIST, format(recup, ','), 100 * recup / max(1, int((~con).sum())), float(np.nanmedian(dist_cam)) if recup else 0))
if gc_sin_parte:
    print('  %d puntos en frentes del Gobierno Central sin parte de vialidad enlazada no cuentan para ninguna' % gc_sin_parte)
print('  por tipo de vía:')
for k, tv in enumerate(META['vp']['tipos']):
    m = (parte >= 0) & (tipo_vp[np.maximum(parte, 0)] == k)
    print('    %-26s %s' % (tv, ' · '.join('%s %s' % (nt.lower(), format(int((m & (tipo_np == t)).sum()), ',')) for t, nt in enumerate(NOMBRE_TIPO))))
por_av = {}
for v, c in cuenta_vp.items():
    a = por_av.setdefault(int(nom_vp[v]), [0, 0, 0, 0])
    for t in range(3):
        a[t] += c[t]
    if prio_vp[v] >= PRIO_MIN:
        a[3] += c[0]
print('  por vía: %d avenidas con puntos; las 15 con más cepas vacantes («en prioritarias»: cepas de sus partes Muy Alta, Alta y Media):' % len(por_av))
for a, c in sorted(por_av.items(), key=lambda kv: (-kv[1][0], nom_av[kv[0]]))[:15]:
    print('    %-44s cepas %5s · tocones %5s · muertos %5s · cepas en prioritarias %5s' % (nom_av[a][:44], format(c[0], ','), format(c[1], ','), format(c[2], ','), format(c[3], ',')))

# ---------- escritura: hasta aquí nada se había escrito ----------
os.makedirs(SALIDA, exist_ok=True)
for nombre, datos in archivos.items():
    ruta = os.path.join(SALIDA, nombre)
    if not (os.path.exists(ruta) and open(ruta, 'rb').read() == datos):
        open(ruta, 'wb').write(datos)
sumas = {nombre: hashlib.sha256(datos).hexdigest() for nombre, datos in sorted(archivos.items())}
json.dump(sumas, open(os.path.join(SALIDA, 'SUMAS.json'), 'w', encoding='utf-8', newline='\n'), indent=1)
resumen = {
    'nota': 'Lo escribe 03_procesamiento_datos/9_inventario_espacios.py. Cifras de control que revisa verificar_datos.py; construir.py publica corte y avance.',
    'fuente': FUENTE, 'corte': CORTE,
    'insumo': {'archivo': os.path.basename(INV_RUTA), 'sha256': INV_SHA, 'bytes': os.path.getsize(INV_RUTA)},
    'frentes_sha256': FRENTES_SHA, 'vp_sha256': VP_SHA, 'formato': FORMATO, 'escala': ESCALA, 'distancia_max_m': DIST,
    'tipos': NOMBRE_TIPO,
    'registros_por_tipo': {k: por_tipo_inv[k] for k in sorted(por_tipo_inv)},
    'puntos_por_tipo': [int((tipo_arr == t).sum()) for t in range(3)],
    'sin_frente': int((~con).sum()),
    'frentes_con_espacio': {'archivo': ARCHIVO_FR, 'formato': FORMATO_FR, 'frentes': len(cuenta_fr), 'por_tipo': fr_tipo,
                            'frentes_alcaldia': fr_alc, 'alcaldia_por_tipo': fr_tipo_alc,
                            'puntos_por_tipo': pt_tipo, 'puntos_alcaldia_por_tipo': pt_tipo_alc},
    'vialidades_con_espacio': {'archivo': ARCHIVO_VP, 'formato': FORMATO_VP, 'distancia_camellon_m': DIST_VP, 'partes': len(cuenta_vp),
                               'por_tipo': vp_tipo, 'puntos_por_tipo': vp_pts, 'puntos_por_frente': vp_por_frente,
                               'puntos_camellon': vp_camellon, 'sin_frente_recuperados': recup, 'puntos_gc_sin_parte': gc_sin_parte},
    'claves_repetidas': duplicadas,
    'distancia_m': {'mediana': round(float(np.percentile(dd, 50)), 2), 'p75': round(float(np.percentile(dd, 75)), 2), 'p90': round(float(np.percentile(dd, 90)), 2)},
    'por_alcaldia': {cve: {'nombre': nom[cve], 'registros': registros.get(cve, 0), 'puntos': control[cve],
                           'sin_frente': int(sum(1 for i in range(len(puntos)) if cve_pt[i] == cve and frente[i] < 0))} for cve in META['muns']},
}
open(os.path.join(SALIDA, 'RESUMEN.json'), 'w', encoding='utf-8', newline='\n').write(json.dumps(resumen, ensure_ascii=False, indent=1) + '\n')
print('\n%d archivos, %.0f KB en total → %s (%.0f s)' % (len(archivos), total_bytes / 1024, os.path.relpath(SALIDA, RAIZ), time.time() - t0))
print('Siguiente: python 03_procesamiento_datos/verificar_datos.py y python 02_fuente/construir.py')
