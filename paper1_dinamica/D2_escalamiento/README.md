# D2: escalamiento (los tiempos del paper)

Archivos: `d2_escalamiento.sbatch` (job array de 33 tareas, una a la vez), `resumen_d2.py`.

Redes W4-U generadas con `clusterExperimentos/E2/gen_w4.py` (misma configuración y semilla 1; solo
cambia `--n`): 500, 1,000, 2,000, 5,000, 10,000, 20,000 y 50,000 eventos. La de 2,000 es idéntica a
`experiments/politicas_w4u_n2000_s1.json`. Cada tarea la regenera (es determinista) y su sha256
queda en el meta.json. Hay 5 repeticiones por tamaño, salvo 50,000, que lleva 3 para no ocupar el nodo de
tiempos un día entero.

Todo corre sin auditoría (`audit: false` en el meta.json). En el Paper 1, una reconstrucción es solo grafo +
Louvain: sin auditoría no hay eventos excluidos, y por lo tanto tampoco segunda pasada de Louvain
(`t_audit_s`, `t_build_used_s` y `t_louvain_used_s` quedan en 0).

Por cambio (escenario mixto, 500 cambios, sin reconstrucciones) se mide el tiempo de la Q completa,
de la Q incremental y de la actualización del grafo. Desde 10,000 eventos la Q completa (~1.3 s con 10,000,
~6 s con 20,000 y ~45 s con 50,000) se mide solo en 50 cambios repartidos parejo; el meta.json lo dice en
`networkx_sample`, y en los demás cambios `q_networkx` y `t_networkx_s` son null.

Además se mide **una reconstrucción completa** por tamaño (`--final-rebuild`): al terminar los cambios se
reconstruye una vez más. Se guardan el tiempo total y el de cada fase: grafo, Louvain, e índices + Q
desde cero. Quedan en `final_rebuild` del resumen, en las columnas `rebuild_*` del csv y en
`fig_d2_reconstruccion`. El build inicial sigue el mismo camino y queda en `initial_build_s`. Con estos
tiempos D5 estima sus segundos.

La reconstrucción final pasa por la regla de aceptación (ver el README de `paper1_dinamica/`), así que su
tiempo se separa en dos:
- `rebuild_single_s`: la reconstrucción con un solo Louvain. Es la que usan la figura y el modelo de costo
  de D5. Si se quedó la vigente (`rebuild_chosen`), no incluye reindexar.
- `rebuild_extra_s`: lo que agrega la regla, es decir `rebuild_t_guard_s` (la Q de la vigente y la de cada
  intento) más `rebuild_t_retries_s` (los reintentos completos). `rebuild_louvain_runs` da las corridas de
  Louvain. En `fig_d2_reconstruccion` va como una línea aparte.

Cada meta.json guarda `max_rss_mb`, el pico de memoria del proceso, porque el cluster no tiene accounting.

### Dimensionamiento previo (medido en local con i7-1165G7, sin auditoría: 30 cambios, una reconstrucción final)

| eventos | aristas | reconstrucción | grafo / Louvain | Q completa | por cambio (grafo + Q incr.) | memoria pico |
|---|---|---|---|---|---|---|
| 2,000 | 37 mil | 0.9 s | 0.4 / 0.5 s | 40 ms | 0.4 ms | 0.14 GB |
| 5,000 | 233 mil | 6.1 s | 2.8 / 2.9 s | 0.28 s | 1.2 ms | 0.41 GB |
| 10,000 | 937 mil | 26.5 s | 11.4 / 13.7 s | 1.3 s | 2.4 ms | 1.46 GB |
| 20,000 (estimado) | ~3.7 M | ~2 min | | ~6 s | ~5 ms | 5.5–6 GB |
| 50,000 (estimado) | ~23 M | ~13 min | | ~45 s | ~12 ms | 30–37 GB |

Las estimaciones extrapolan de 5,000 a 10,000:
- las aristas crecen como n² (W4-U es denso);
- la reconstrucción crece como n^2.1, repartida casi por mitades entre grafo y Louvain;
- la Q completa crece como n^2.2 (es lineal en las aristas);
- la memoria crece entre n^1.9 y n² (~1.6 kB por arista).

Por tarea (dos reconstrucciones, 50 Q completas y 500 cambios), en local:
- 20,000: ~9 min;
- 50,000: ~65 min, de los cuales ~40 son las Q completas.

### Medido en el cluster (node255, Opteron 6274, job 1775935, commit `b224701`)

| eventos | aristas | Q completa | Q incremental | veces | reconstrucción | memoria pico |
|---|---|---|---|---|---|---|
| 500 | 3.4 mil | 7 ms | 42 µs | 166 | 0.22 s | 0.1 GB |
| 2,000 | 37 mil | 66 ms | 98 µs | 674 | 2.1 s | 0.1 GB |
| 10,000 | 937 mil | 1.75 s | 387 µs | 4,526 | 44 s | 1.1 GB |
| 20,000 | 3.7 M | 7.2 s | 734 µs | 9,803 | 3.0 min | 3.7 GB |
| 50,000 | 23.5 M | 48 s | 1.8 ms | 26,479 | 21.6 min | 22.7 GB |

- La Q completa y la reconstrucción crecen casi lineales en el número de aristas; la Q incremental, mucho
  más despacio.
- Con 20,000, la reconstrucción se reparte en grafo ~95 s, Louvain ~74 s y Q ~7 s.
- En 50,000 la regla de aceptación reintentó 2 veces en las 3 reconstrucciones finales (5 corridas de
  Louvain en lugar de 3); por eso `rebuild_extra_s` es alto y muy variable en ese tamaño.
- El tiempo de actualizar el grafo en 50,000 varía mucho entre repeticiones (22 ± 22 ms).
- D2 completo tardó ~5.5 h.

## Corrida (partición `amd`, node255 en exclusiva)

El plan original era node422 (`gold_noIB`, Xeon Gold 6342), pero los nodos gold estuvieron ocupados (Slurm
estimaba el arranque a seis semanas). Se usó node255: mismo procesador que D1, D3, D4 y D5, 64 GB. El
sbatch pide:
- `--partition=amd --nodelist=node255 --exclusive`: todas las tareas en el mismo nodo, sin otros trabajos;
- `--mem=60G`: cabe en los nodos de 64 GB y deja margen sobre los 22.7 GB de 50,000;
- `--time=06:00:00` por tarea: la de 50,000 tardó ~70–75 min.

1. **Primero, 20,000 solo**: `PILOT=1 REPS=1 sbatch --array=5 d2_escalamiento.sbatch` (30 cambios, muestra
   de 10, ~8 min).
   - Revisa en su meta.json `max_rss_mb`, `initial_build_s` y `replications[0].final_rebuild`.
   - Para pasar a 50,000: la reconstrucción y la Q completa crecen ~6–7 veces y la memoria ~6.
2. Completa: `sbatch d2_escalamiento.sbatch` (33 tareas: las 0–29 son 5 repeticiones de cada tamaño hasta
   20,000, con 20,000 en 25–29, y las 30–32 son 50,000).
3. `python3 resumen_d2.py` → `resultados/d2_escalamiento.csv` y una tabla con media ± IC95 por tamaño,
   incluidas la reconstrucción y la memoria. Avisa si alguna corrida tiene auditoría.

`--exclusive`, `taskset` a un núcleo, `*_NUM_THREADS=1` y `%1`: nada más corre en el nodo mientras se mide.
Para medir en otro nodo, pasa `--partition` y `--nodelist` en la línea de comandos (mandan sobre el
archivo), pero corre todas las tareas en el mismo nodo.

## Opciones
- `CHANGES`, `NX_SAMPLE_FROM` (10000), `NX_SAMPLE` (50), `SEED`.
- `TIMING_CORE`: por defecto el primer núcleo permitido.
- Repeticiones: `REPS_BY_SIZE` en el sbatch (5 por tamaño y 3 para 50,000). `REPS=n` pone n a todos los
  tamaños. Si cambias cualquiera de los dos, ajusta `--array` al total de tareas.
