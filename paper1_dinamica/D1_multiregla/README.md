# D1 multirregla: exactitud con políticas de varias reglas

Igual que [D1](../D1_exactitud/), pero con políticas de 3 a 5 reglas: cada operación mete o saca un
**bloque** de reglas (nodos) a la vez, y una alta o reactivación asigna el bloque completo a una comunidad
con la ganancia de bloque ΔQ_{B→x} = K_{B,x}/m − D_x·K_B/(2m²) (`best_community` en `devac/monitor.py`).

Archivos: `d1_multiregla.sbatch` (job array de 6 tareas) y `resumen_d1_multi.py`. El driver es
`D1_exactitud/run_d1.py`, sin cambios salvo la opción `--scale-changes`.

## Conjunto
`experiments/politicas_w4u_multi_n2000_s1.json`: las **mismas 2,000 reglas de W4-U**, agrupadas en 510
políticas de 3, 4 o 5 reglas que comparten rol y efecto (como los permisos de un rol). El generador, la
regla de agrupación, la Q inicial y el cambio de rol en el escenario mixto están documentados en
[D3 multirregla](../D3_multiregla/README.md).

## Cambios
Los mismos volúmenes que D1, escalados al número de políticas (`--scale-changes 2000`):
1,500 → 382 desactivaciones (salen ~1,500 reglas) y 5,000 → 1,275 operaciones mixtas (entran ~3,200 y
salen ~3,050 reglas; en D1 son ~3,280 y ~2,960). Mismas probabilidades por tipo que en D1; en altas y
actualizaciones se cambia un valor en **cada** regla de la política. La repetición r usa la semilla 1000 + r.
Se compara contra un build completo cada 15 cambios (~25 y ~85 comparaciones por corrida).

## Corrida (partición `amd`)
1. Piloto: `PILOT=1 REPS=1 sbatch --array=0-1 d1_multiregla.sbatch` (100 cambios sin escalar)
2. Completa: `sbatch d1_multiregla.sbatch` (2 escenarios × 3 repeticiones)
3. `python3 resumen_d1_multi.py` → `resultados/d1_multiregla.csv`: las columnas de `d1_exactitud.csv`
   más `policies_changed`, `rules_in`, `rules_out`, `rules_role_changed`, `community_assignments` y
   `new_community_assignments`.

Sin auditoría; los tiempos no van al paper. Crudos en `resultados/crudo/d1_multi/<JOB>/`.
