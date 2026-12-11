# E9: varias computadoras, y varias copias en cada una

Híbrido de E7 (muchas copias en una computadora) y E8 (una copia en cada una de varias computadoras):
**M nodos de copias × K copias por nodo**. Las copias, los clientes y las mediciones (fase A de capacidad,
fase B con cambios y un reacomodo, oráculo, desglose) son los de E8; E9 agrega:

- `run_e9.py principal`: recorre las configuraciones M × K. Por cada una manda la foto a las copias que usa,
  sube la carga en escalones hasta saturar (fase A) y luego aplica cambios con carga fija (fase B).
- `run_e9.py nodo`: corre una vez en cada nodo de copias. Lanza ahí K copias de E8 (`run_e8.py copia`), cada
  una fija en su propio núcleo físico (sin los núcleos virtuales), y en modo repetidor hace de **repetidor**.

## Dos modos (`MODO_RED`, una corrida por modo)

| modo | cómo llegan los cambios a las copias | el principal espera por cambio |
|---|---|---|
| `repetidor` (por defecto) | el principal manda cada cambio una vez a cada nodo; el repetidor lo reparte a sus K copias dentro del nodo y contesta con un solo acuse cuando todas lo aplicaron | M acuses |
| `directo` | cada copia está conectada al principal, como en E8; el principal manda cada cambio a las M × K copias | M × K acuses |

En los dos modos los clientes le piden directo a cada copia. A diferencia de E8 (donde cada cliente hablaba
con todas las copias), cada copia recibe solicitudes de solo 8 clientes (`--clientes-por-copia`): en cada
configuración se usan min(clientes, 8 × copias) clientes, repartidos entre los nodos de clientes. Motivo:
con 128 clientes conectados a una sola copia, el p95 con carga baja subía de ~2 ms a ~10 ms (prueba del
10 de diciembre: 8 contra 128 clientes con 1×1, la misma capacidad pero distinta base), y la regla de
saturación (p95 > 10 × el primer escalón) se volvía demasiado permisiva.
Comparar los dos modos contesta si el repetidor acorta el tiempo para que un cambio llegue a todas.

Diferencia con E7: aquí cada copia es un proceso aparte que arma su propia copia de DEvAC (como en E8),
no comparte memoria con las demás. Así el código de la copia es exactamente el de E8.

## Configuraciones

Las 16 combinaciones de M y K en {1, 2, 4, 8}, ordenadas por total de copias (1 a 64). Las que suman 8
(1×8, 2×4, 4×2, 8×1) se comparan para ver si conviene juntar las copias o repartirlas; 8×1 es E8.
Un nodo intel (Xeon X5675) tiene 12 núcleos físicos: el repetidor usa uno y las copias hasta 8 más.

## Qué se mide (además de lo de E8)

- `reparto_local_p50_ms` / `p95`: del momento en que el repetidor recibe un cambio al acuse de su última
  copia (solo modo repetidor).
- `nodos`, `por_nodo`, `copias`, `modo` en cada renglón.
- `p50_p95_por_nodo_cliente` en cada escalón (y en el log del primero): si un nodo de clientes va lento.
- Los CSV se reescriben al terminar cada configuración, así que una corrida cortada conserva lo medido.
- El resumen muestra, por cliente, el ritmo más alto que pidió sin atrasarse: con eso se decide cuántos
  nodos amd hacen falta para la corrida completa.

## Cómo correrlo

```bash
cd ~/devac/clusterExperimentos/E9
bash e9_enviar.sh piloto                             # 3 intel + 1 amd con 8 clientes, ~1 h
N=2000 bash e9_enviar.sh completo                    # 9 intel + 4 amd (128 clientes), 3 reps, 16 configuraciones
N=2000 MODO_RED=directo bash e9_enviar.sh completo   # lo mismo sin repetidor
N=2000 bash e9_enviar.sh desglose                    # en qué se va el tiempo con 1x8, 8x1 y 8x8
python3 resumen_e9.py ~/devac_resultados/e9/<CORRIDA> [<OTRA_CORRIDA> ...]
```

Variables: `CONFIGS="1x1 2x4 ..."`, `NA` (nodos amd), `CLIENTES_POR_NODO`, `REPS`, `STEP` (segundos por
escalón, 30 por defecto), `TIEMPO`, `AMD_EXCLUSIVO=0`, `EXCLUIR=node79` (nodos que no se deben usar),
`CLIENTES_PART=intel` y `CLIENTES=128` (clientes en nodos intel, 12 por nodo, cuando faltan nodos amd). Puertos: principal 5640 (`E8_PORT`), repetidor 5700
(`E9_RELAY_PORT`, solo dentro del nodo), copias 5660 + i (`E9_DATA_PORT`).

El piloto usa pocos clientes a propósito: cada uno tiene que pedir mucho, y así se ve hasta qué ritmo aguanta
un cliente antes de atrasarse. Con 64 copias, si cada una atiende como en E8 (~6,300/s), harían falta
~400 mil solicitudes/s.

## Archivos

`run_e9.py`, `resumen_e9.py`, `e9_enviar.sh` (manda los dos trabajos), `e9_lanzar.sh` (corre dentro de cada
trabajo), `e9_nodo.sbatch`. Resultados en `$HOME/devac_resultados/e9/<CORRIDA>/`: `e9_*_escalones.csv`,
`e9_*_cambios.csv`, `e9_*_desglose.csv`, `e9_*_meta.json`, `principal.log`, `nodos.log`, `clientes.log`.
