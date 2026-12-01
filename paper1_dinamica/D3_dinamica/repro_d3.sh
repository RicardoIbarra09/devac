#!/usr/bin/env bash
# reproducibilidad: la misma configuracion piloto de D3 en un Xeon X5675 (particion intel) y en un Opteron 6274
# (particion amd), y despues un job que compara las dos corridas cambio por cambio.
# se lanza desde el nodo de login:  bash ~/devac/paper1_dinamica/D3_dinamica/repro_d3.sh
# XEON_NODE / OPTERON_NODE fijan los nodos (vacio = el que asigne Slurm)
set -euo pipefail

HERE="${DEVAC_DIR:-$HOME/devac}/paper1_dinamica/D3_dinamica"
cd "$HERE"
export PILOT=1 REPS=2 D3_SUBDIR=d3_repro

# --parsable devuelve "jobid" o "jobid;cluster"
X_PART="${XEON_PART:-intel}";  X_NODE="${XEON_NODE:-}"
O_PART="${OPTERON_PART:-amd}"; O_NODE="${OPTERON_NODE:-}"
A=$(sbatch --parsable --array=0-15%32 --partition="$X_PART" ${X_NODE:+--nodelist=$X_NODE} \
      --job-name=p1_d3_repro_xeon d3_dinamica.sbatch)
A="${A%%;*}"
B=$(sbatch --parsable --array=0-15%32 --partition="$O_PART" ${O_NODE:+--nodelist=$O_NODE} \
      --job-name=p1_d3_repro_opteron d3_dinamica.sbatch)
B="${B%%;*}"
C=$(sbatch --parsable --dependency="afterok:$A:$B" --export="ALL,REPRO_A=$A,REPRO_B=$B" compara_repro.sbatch)
C="${C%%;*}"

echo "Xeon ($X_PART${X_NODE:+, $X_NODE}): job $A   Opteron ($O_PART${O_NODE:+, $O_NODE}): job $B   comparacion: job $C (espera a los dos)"
echo "resultado: paper1_dinamica/resultados/d3_reproducibilidad.csv y el .out de p1_d3_repro_compara"
