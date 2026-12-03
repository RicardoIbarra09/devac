# D3 multirregla: dinámica con políticas de varias reglas

Igual que [D3](../D3_dinamica/) para W4-U, pero con políticas de 3 a 5 reglas (el conjunto de
[D1 multirregla](../D1_multiregla/): las mismas 2,000 reglas de W4-U agrupadas por rol en 510 políticas).
La única diferencia con D3 es que el cambio llega en bloques.

Archivos: `d3_multiregla.sbatch` (job array de 40 tareas), `resumen_d3_multi.py` y `q_inicial_multi.py`. El driver es
`run_dynamics.py`.

## Configuración
4 configuraciones (desactivación y mixto, con y sin reconstrucciones; θ = 0.05, regla de aceptación con
tolerancia 0.10 y 2 reintentos) × 10 repeticiones; la repetición r usa la semilla 1000 + r, igual que D3.
Los cambios de D3 se escalan al número de políticas (`--scale-changes 2000`), para mover el mismo volumen
de reglas que D3:

| escenario | D3 (una regla) | D3 multirregla | reglas que entran / salen por repetición |
|---|---|---|---|
| desactivación | 1,000 políticas | 255 políticas (la mitad) | D3: 0 / 1,000 · multirregla: 0 / ~1,000 |
| mixto | 821 operaciones | 209 operaciones | D3: ~534 / ~495 · multirregla: ~510 / ~510 |

Mismas probabilidades por tipo de operación que D3 (`MIXED_WEIGHTS`).

## Generador del conjunto
Comando exacto (desde la raíz del repo; no necesita el cluster, tarda ~1 s):

```
python3 paper1_dinamica/gen_multiregla.py --source experiments/politicas_w4u_n2000_s1.json \
    --agrupar rol --seed 1 --out experiments/politicas_w4u_multi_n2000_s1.json
```

Regla de agrupación (`--agrupar rol`):
1. Se toman las 2,000 reglas de W4-U (`politicas_w4u_n2000_s1.json`, que es `gen_w4.py --n 2000 --seed 1`).
2. Se separan por efecto (allow / deny) y por rol (valor de `subject`; el comodín `*` cuenta como un rol más).
3. Cada grupo se baraja y se corta en políticas de k reglas, con k uniforme en {3, 4, 5}; al final del
   grupo se ajusta k para no dejar 1 o 2 reglas sueltas. Un rol con menos de 3 reglas se sumaría a la
   política más chica de su mismo efecto (con esta semilla no pasa).
4. Se barajan las políticas y se numeran `w4m-000001`…; las reglas, `w4m-000001-e1`…
Todo el azar sale de `random.Random("1-multiregla")` (semilla 1). Resultado: 510 políticas (194 de 3
reglas, 162 de 4 y 154 de 5; 108 deny), las mismas 2,000 reglas, 1,963 combinaciones distintas y la
misma red inicial que W4-U (2,000 nodos, 37,327 aristas).

## Q inicial según la agrupación
`PYTHONHASHSEED=0 python3 paper1_dinamica/D3_multiregla/q_inicial_multi.py` →
`resultados/multiregla_q_inicial.csv` (semillas de Louvain 1001 a 1010, las de D3):

| agrupación | políticas | Q de DEvAC (cada política completa en una comunidad) | Q de Louvain sobre las reglas, sin la restricción |
|---|---|---|---|
| una regla por política (W4-U) | 2,000 | 0.4186 (0.4167–0.4202) | 0.4188 (0.4159–0.4205) |
| por rol (la que se usa) | 510 | 0.4138 (0.4115–0.4157) | 0.4184 (0.4152–0.4215) |
| al azar (`--agrupar azar`, solo referencia) | 499 | 0.0552 (0.0542–0.0565) | 0.4177 (0.4138–0.4203) |

Agrupar por rol cuesta ~0.005 de Q frente a Louvain sin restricción; al azar, la restricción de que la
política entera vaya a una comunidad hunde la Q. D1 y D3 no se corren con la agrupación al azar.

## Cambio de rol en el escenario mixto
Igual que en D3, un alta o una actualización cambia en cada regla un valor de una dimensión al azar
(sujeto, recurso, ubicación, horario o acción) tomado de otra política; si toca el sujeto, la regla
puede cambiar de rol y la política deja de ser de un solo rol. No se corrige (para que el plan sea el de
D3); los resúmenes cuentan por repetición cuántas reglas cambiaron de rol (`rules_role_changed`).

## Corrida (partición `amd`)
1. Piloto: `PILOT=1 REPS=1 sbatch --array=0-3 d3_multiregla.sbatch` (100 cambios sin escalar)
2. Completa: `sbatch d3_multiregla.sbatch`
3. `python3 resumen_d3_multi.py` → `resultados/d3_multiregla.csv`: las columnas de `d3_dinamica.csv` más
   `rules_in`, `rules_out`, `rules_role_changed`, `community_assignments` y `new_community_assignments`. En
   pantalla: Q media ± IC95, reconstrucciones por repetición, cuántas conservaron la partición vigente, reglas
   que entraron y salieron, reglas que cambiaron de rol y cuántos bloques abrieron una comunidad nueva.

Sin auditoría; los tiempos no van al paper (nodos compartidos). Crudos en `resultados/crudo/d3_multi/<JOB>/`.
