# Paper 1: dinámica de la red de eventos (Mathematics)

Experimentos del primer paper: mantener exacta y barata la modularidad de la red de eventos mientras
las políticas cambian, y decidir con el estrés acumulado (Σ|ΔQ|) cuándo reconstruir. El paper de DEvAC
(E1–E3 en `clusterExperimentos/`) cita este.

**Sin auditoría.** La reconfiguración dinámica del Paper 1 es solo la red de eventos y su partición. La
auditoría es consistencia de políticas y va en el paper de DEvAC.
- `run_dynamics.py` (y `run_d1.py`) corren sin auditoría por defecto; `--audit` la prende.
- Una reconstrucción es grafo + Louvain. Sin auditoría no hay eventos excluidos, y por lo tanto tampoco
  segunda pasada de Louvain.
- Cada meta.json registra `"audit": false`, y los resúmenes avisan si encuentran una corrida con auditoría.
- En DEvAC (`ModularityMonitor`, API, E1–E3) la auditoría sigue activa por defecto.

## Regla de aceptación de la reconstrucción

`networkx.louvain_communities` a veces se atora en un óptimo local malo con ciertas semillas. Ejemplo:
`politicas_un_evento`, desactivación, `--rebuild-every 50`, `--seed 1`, `--rep 6`. Con networkx 3.7, la
reconstrucción #14 (cambio 700) da 28 comunidades y Q = 0.066; el mismo grafo con otras semillas da
0.21–0.24. En W4-U de 20,000 pasó en ~2 % de las reconstrucciones. La Q incremental está bien; el problema
es la partición. Por eso `ModularityMonitor` revisa cada reconstrucción antes de aceptarla.

Con el grafo nuevo ya construido, la regla compara candidatos:
1. **Q_actual:** la Q de la partición vigente sobre el grafo nuevo. Una política activa con nodos pero sin
   comunidad va en una comunidad propia, y se registra en `unassigned_nodes`/`unassigned_policies` (no
   debería pasar).
2. **Intento 1:** Louvain con la siguiente semilla del detector, mapeado a una comunidad por política (y
   con auditoría, más la segunda pasada). Su Q se calcula sobre la partición por políticas que de verdad
   se usaría.
3. **Reintentos:** si el intento queda por debajo de `Q_actual − tolerancia·|Q_actual|`, se corre Louvain
   otra vez con la siguiente semilla, hasta `reintentos` veces más. Se deja de reintentar en cuanto un
   intento queda dentro de ese margen. Con Q_actual ≤ 0 el margen no rechaza particiones iguales o mejores.
4. **Elección:** queda la de mayor Q entre **todos** los candidatos, la vigente incluida. En empate
   (diferencia ≤ 1e-12) queda la vigente.

La tolerancia **solo decide cuándo reintentar**: aun si el primer intento está dentro de la tolerancia,
la vigente se queda si tiene mayor Q. Si se queda la vigente:
- las comunidades y los índices del evaluador no cambian;
- el estado de Q (m, L_c, D_c) sí se recalcula sobre el grafo nuevo, porque los pesos son nuevos. Después
  de eso la Q incremental coincide con networkx.

En todos los casos el estrés vuelve a 0. La regla aplica a toda reconstrucción, tanto la del estrés como la
periódica de `--rebuild-every`. En el build inicial no hay vigente: se acepta el primer Louvain y se
registra como `inicial`.

Parámetros (en `ModularityMonitor` y en `run_dynamics.py`/`run_d1.py`):

| argumento | por defecto | qué hace |
|---|---|---|
| `--rebuild-tolerance` | 0.10 | margen relativo bajo Q_actual para reintentar |
| `--rebuild-retries` | 2 | reintentos de Louvain como máximo (3 corridas en total) |
| `--no-rebuild-guard` | — | sin la regla: siempre se acepta el primer Louvain, exactamente como antes |

Qué se registra:
- **`last_rebuild_stats` y `get_stats()`:**
  - `q_current`, `q_attempts`, `seeds`, `attempts`, `retries` y `chosen` (`vigente`, `intento<k>` o
    `inicial`);
  - los tiempos: `t_louvain_attempts_s` por intento, `louvain_runs`, `t_guard_s` (la Q de la vigente y la
    de cada intento) y `t_retries_s`.
- **Cada fila de `run_dynamics.py`:** los acumulados `rebuilds_kept_current`, `rebuilds_with_retry` y
  `retries_total`, más `rebuild_chosen`.
- **El resumen de cada repetición:** esos totales, `rebuilds_kept_current_no_bad` (se quedó la vigente
  sin ningún intento malo) y `rebuild_log`, con una entrada por reconstrucción.
- **El meta.json:** guarda los parámetros en `rebuild_guard`.
- **`resumen_d3.py`, `resumen_d4.py` y `resumen_d5.py`:** muestran las columnas y avisan si un resumen
  mezcla corridas con parámetros distintos. Las corridas de antes de la regla salen como
  `sin regla (anterior)`.
- **D2:** separa el costo con un solo Louvain del extra de la regla (ver su README).

Sensibilidad: el caso real de arriba y D5 pequeño se corren con `--rebuild-tolerance` 0.05, 0.10 y 0.20.
La prueba `tests/test_rebuild_guard.py::test_caso_real_d5_rep6` (marcada `slow`, se corre con
`pytest -m slow`) reproduce el caso real. Se omite si networkx no es la 3.7.

## Conjuntos

| papel | conjunto | notas |
|---|---|---|
| principal | `experiments/politicas_w4u_n2000_s1.json` (W4-U, 2,000 eventos) | 1,963 combinaciones de atributos distintas |
| secundario | `experiments/politicas_un_evento.json` (2,000 eventos) | solo 1,167 combinaciones distintas: sin auditoría que los quite, ~42 % de sus eventos repiten a otro |
| escalamiento | W4-U de 500 a 50,000 eventos (`clusterExperimentos/E2/gen_w4.py`, semilla 1) | D2 y la red grande de D5 (20,000) |
| varias reglas | `experiments/politicas_w4u_multi_n2000_s1.json` (`gen_multiregla.py`, semilla 1) | las mismas 2,000 reglas de W4-U en 510 políticas de 3 a 5 reglas que comparten rol y efecto; misma red inicial. D1 y D3 multirregla |

Las políticas de varias reglas se agrupan por rol y no al azar: la comunidad es de la política completa,
así que si sus reglas no se parecen quedan juntas de todos modos y la Q inicial cae de 0.42 a ~0.05
(`gen_multiregla.py --agrupar azar`). Agrupadas por rol, la Q inicial es 0.41, como en W4-U
(`resultados/multiregla_q_inicial.csv`, ver [D3 multirregla](D3_multiregla/README.md)).

En los sbatch y en los paneles de `fig_d5_periodico`, W4-U va primero.

## Experimentos

| Exp. | Pregunta | Sección (tentativa) | Figuras | Partición | Tiempos al paper |
|---|---|---|---|---|---|
| [D1](D1_exactitud/) | ¿La Q incremental es igual a la de networkx y el grafo incremental igual a un build completo? (W4-U y un evento) | 4.1 Exactitud | `fig_d1_exactitud` · tabla `d1_exactitud.csv` | `amd` | no |
| [D2](D2_escalamiento/) | ¿Cuánto cuesta por cambio la Q completa, la incremental y actualizar el grafo, y cuánto una reconstrucción completa (grafo + Louvain, por fase), según el tamaño (W4-U de 500 a 50,000 eventos; 3 repeticiones en 50,000)? | 4.2 Costo y escalamiento | `fig_d2_escalamiento`, `fig_d2_reconstruccion`, `fig_d2_costo_en_el_tiempo_n2000` · tabla `d2_escalamiento.csv` | `amd`, node255 en exclusiva | **sí, solo D2** |
| [D3](D3_dinamica/) | ¿Cómo evolucionan Q y el estrés con y sin reconstrucciones? ¿Es reproducible entre máquinas? | 4.3 Dinámica | `fig_d3_estres_<conjunto>`, `fig_d3_q_<conjunto>` · tablas `d3_dinamica.csv`, `d3_reproducibilidad.csv` | `amd` (+ `intel` para reproducibilidad) | no |
| [D4](D4_sensibilidad/) | ¿Cómo cambian reconstrucciones, Q promedio y costo con el umbral θ? | 4.4 Sensibilidad al umbral | `fig_d4_sensibilidad` · tabla `d4_sensibilidad.csv` | `amd` | no |
| [D1 multirregla](D1_multiregla/) · [D3 multirregla](D3_multiregla/) | D1 y D3 con políticas de 3 a 5 reglas: ¿la Q incremental sigue siendo exacta y la dinámica parecida cuando cada cambio mete o saca un bloque? | renglones en las tablas de exactitud y dinámica | tablas `d1_multiregla.csv`, `d3_multiregla.csv` (sin figuras nuevas) | `amd` | no |
| [D5](D5_periodico/) | Con los mismos cambios, ¿qué costo (reconstrucciones, nodos + aristas reconstruidos) y qué Q da reconstruir cada k cambios frente a la regla de estrés? W4-U de 2,000 y de 20,000, y un evento | 4.5 Comparación con reconstrucción periódica | `fig_d5_periodico`, `fig_d5_periodico_estimado` · tabla `d5_periodico.csv` | `amd` | no (los segundos son una estimación con D2) |

Los números de sección y figura se ajustan cuando el borrador del paper los fije.

## Estructura

```
paper1_dinamica/
  run_dynamics.py     driver de D2 a D5 (D1 lo reutiliza)
  entorno.py          lo que va en cada meta.json: nodo, cpu (lscpu), pip freeze, commit, árbol limpio, TIMING
  datos.py            lectura de resultados para los resúmenes y las figuras
  common.sh           entorno de los sbatch; TIMING=1 (taskset, un núcleo) o TIMING=0 (srun --cpu-bind=cores)
  gen_multiregla.py   conjunto de políticas de 3 a 5 reglas (D1 y D3 multirregla)
  D1_exactitud/ ... D5_periodico/, D1_multiregla/, D3_multiregla/   sbatch + resumen + README
  figuras/make_figures.py   todas las figuras desde resultados/
  resultados/         tablas resumen (en git); resultados/crudo/<dN>/<JOB>/ queda fuera de git
```

## Infraestructura (Xiuhcoatl, SLURM 22.05, sin accounting)

Todo el Paper 1 corrió en la partición `amd`, con procesadores **AMD Opteron 6274** (2 sockets, 32 núcleos,
64 GB o más por nodo). Los tiempos (D2) se midieron en un solo nodo de esa partición, reservado en exclusiva. La
prueba de reproducibilidad de D3 usa además la partición `intel`.

| Experimentos | Dónde | Cómo | Tiempos al paper |
|---|---|---|---|
| D2 | `amd`, **node255** (Opteron 6274, 64 GB) | `--exclusive`, una tarea a la vez (`%1`), `taskset` a un núcleo, `*_NUM_THREADS=1` (`TIMING=1`), `--mem=60G`, `--time=06:00:00` por tarea | sí |
| D1, D3, D4, D5 | `amd`, los nodos que asigne Slurm (en las corridas: node220, 223, 229, 236, 245, 258, 269, 270, entre otros) | sin `--exclusive`, `--cpus-per-task=2` (un módulo: dos hilos comparten la FPU), `--mem=8G` (16G en la red grande de D5), `--array=...%32` (`%14` en la red grande), `srun --cpu-bind=cores` (`TIMING=0`) | no: el meta.json dice `"timing": "timing_not_reported"` |
| Reproducibilidad de D3 | `intel` (Xeon X5675) y `amd` (Opteron 6274) | la misma configuración piloto en las dos arquitecturas | no |

Por qué así:
- **D1, D3, D4 y D5 reportan resultados de la red** (Q, grafo, reconstrucciones, nodos + aristas
  reconstruidos), que no dependen de la máquina: los cambios y Louvain usan semilla y `PYTHONHASHSEED=0`
  fija el orden de conjuntos y diccionarios. Por eso pueden repartirse en muchos nodos compartidos. Solo se
  paga en tiempo de espera; la memoria queda reservada con `--mem`.
- **D2 reporta tiempos**: todas sus tareas corren en el mismo nodo, una a la vez, en un solo núcleo y sin
  otros trabajos en el nodo, para que la diferencia entre tamaños venga del tamaño y no de la máquina.
- **D2 se planeó en node422 (`gold_noIB`, Xeon Gold 6342)**, pero los nodos gold (node414, 417, 419 y 422)
  estuvieron ocupados y Slurm estimaba el arranque a seis semanas. Se movió a node255, con el mismo
  procesador que D1, D3, D4 y D5, así que los segundos estimados de D5 salen de la misma familia de
  procesador en la que corrió D5.
- **`amd256`** (Opteron 6274 con 256 GB) quedó con un solo nodo en servicio (node227; node218 en drain y
  node219 caído). Por eso se usó `amd`.

Notas:
- Todos los sbatch llevan `--mem` explícito: sin él los trabajos se quedan en cola (`DefMemPerNode=UNLIMITED`).
- Los resúmenes y las figuras se corren con el venv activo (`source ~/venvs/devac/bin/activate`): el Python
  del nodo de login es antiguo y no tiene networkx ni `statistics.fmean`.
- El `cpu_affinity` del meta.json muestra los CPUs que recibió cada tarea; con `lscpu -e` se puede
  confirmar que son del mismo módulo.

## Puesta en marcha

1. En el cluster, `~/devac` en el commit que se va a medir (queda en cada meta.json, junto con `dirty`).
2. Venv con Python 3.12: `python3 -m venv ~/venvs/devac && pip install pydantic networkx numpy` (otra ruta:
   `DEVAC_VENV=...`). networkx 3.7 (la prueba lenta del caso real de la regla de aceptación lo exige).
3. Piloto de D2 con 20,000 eventos en node255 (~8 min):
   `cd ~/devac/paper1_dinamica/D2_escalamiento && PILOT=1 REPS=1 sbatch --array=5 d2_escalamiento.sbatch`.
   Con su `max_rss_mb`, `initial_build_s` y `final_rebuild` se confirman `--mem` y `--time` (ver el README de D2).
4. Pilotos en `amd` (con un `--time` corto entran antes por backfill):
   - `cd ~/devac/paper1_dinamica/D1_exactitud && PILOT=1 REPS=1 sbatch --time=00:30:00 --array=0-3 d1_exactitud.sbatch`
   - `cd ~/devac/paper1_dinamica/D4_sensibilidad && PILOT=1 REPS=1 sbatch --time=00:30:00 --array=0-7 d4_sensibilidad.sbatch`
   - `cd ~/devac/paper1_dinamica/D3_dinamica && PILOT=1 REPS=2 sbatch --time=01:00:00 --array=0-15 d3_dinamica.sbatch`
   - `cd ~/devac/paper1_dinamica/D5_periodico && PILOT=1 REPS=1 sbatch --time=02:00:00 --array=0-8 d5_grande.sbatch`
5. Corridas completas: ver el README de cada experimento. Orden: D1, D2 y D4 primero; con D4 se elige θ para
   D3 (se usó 0.05); luego D3 y D5.
   - D2 completo tardó ~5.5 h en node255 (las tres tareas de 50,000 son ~3.5 h).
   - En `amd` los arrays más grandes son D5 (360 tareas, más 27 de la red grande) y D3 (80).
6. Resúmenes (en el cluster, con el venv activo, o en local): `python3 paper1_dinamica/D<N>_*/resumen_d<N>.py`
   → `resultados/*.csv`. D2 antes que D5: los segundos estimados de D5 salen de `resultados/d2_escalamiento.csv`.
7. Reproducibilidad de D3: `bash ~/devac/paper1_dinamica/D3_dinamica/repro_d3.sh` (Xeon X5675 contra Opteron).
8. Figuras (donde haya matplotlib: `poetry install --with charts`):
   `poetry run python paper1_dinamica/figuras/make_figures.py` (toma el job más reciente que no sea piloto de cada experimento).

Para traer los crudos del cluster: `rsync -av xiuhcoatl:devac/paper1_dinamica/resultados/ paper1_dinamica/resultados/`.

## Corridas que alimentan el paper

Todas en el cluster, sin auditoría. Los resúmenes toman el job más reciente que no sea piloto.

| Exp. | Job(s) | Commit | Nodo(s) | Nota |
|---|---|---|---|---|
| D1 | 1773936 | `77ade4e` | `amd` | anterior a la regla de aceptación; D1 no reconstruye, así que no la usa |
| D2 | 1775935 | `b224701` | node255 | tiempos del paper |
| D3 | 1775256 | `b224701` | `amd` | θ = 0.05 en los dos conjuntos |
| D4 | 1775289 | `b224701` | `amd` | |
| D5 | 1775322 (2,000) y 1775355 (20,000) | `b224701` | `amd` | segundos estimados con D2 (node255) |
| D1 multirregla | | | `amd` | 382 desactivaciones y 1,275 operaciones mixtas (los cambios de D1 escalados a 510 políticas) |
| D3 multirregla | | | `amd` | 255 desactivaciones y 209 mixtas; θ = 0.05 |
| Reproducibilidad D3 | 1776428 (Xeon) · 1776444 (AMD) · 1776460 (comparación) | b224701 | `intel` (node114, 141–143) y `amd` (node220, 223, 225, 253) | 16 corridas piloto (100 cambios, 2 reps); diferencia 0 en Q, ΔQ, estrés, reconstrucciones, nodos, aristas y políticas |

Corridas anteriores a la regla de aceptación (commit `77ade4e`), que se conservan en `crudo/` para comparar
"sin regla" contra "con regla": D3 1773984 (piloto) y 1774712, D4 1773948 y 1774745, D5 1774093 y 1774778,
D5 grande 1774116 y 1774811. Las dos series sin regla dan resultados idénticos, lo que confirma la
reproducibilidad entre corridas.

## Semillas

La repetición r usa `SEED*1000 + r` para su secuencia de cambios y para Louvain; las dos quedan en el
meta.json (`plan_seeds`, `louvain_seeds`). Con y sin reconstrucciones (D3), para todos los θ (D4) y para
todas las estrategias de D5 (que usa las semillas de D3), la misma r aplica exactamente los mismos cambios,
así que las comparaciones son pareadas.

Cada meta.json guarda también `max_rss_mb`, el pico de memoria del proceso, porque el cluster no tiene
accounting.
