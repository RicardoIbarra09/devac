#!/usr/bin/env bash
# e9_enviar.sh -- manda E9 como dos trabajos de Slurm que se encuentran por la carpeta compartida (como E8):
#   uno en nodos intel: el primero es el principal; en cada uno de los demas corre un "nodo" con K copias
#   otro en nodos amd: los clientes que piden
# Uso:
#   bash e9_enviar.sh piloto                         # 3 intel + 1 amd (8 clientes), 1 repeticion, 1x1 1x2 2x1 2x2 2x4
#   N=2000 bash e9_enviar.sh completo                # 9 intel + 4 amd, 3 repeticiones, las 16 configuraciones
#   N=2000 MODO_RED=directo bash e9_enviar.sh completo   # lo mismo sin repetidor, para comparar
#   N=2000 bash e9_enviar.sh desglose                # en que se va el tiempo de cada respuesta con 1x8, 8x1 y 8x8
# Variables utiles: MODO_RED (repetidor|directo), CONFIGS ("1x1 2x4 ..."), NA (nodos amd), CLIENTES_POR_NODO,
#   REPS, STEP, TIEMPO, AMD_EXCLUSIVO=0 (comparte los nodos amd: arranca antes, pero hay que revisar atrasos),
#   EXCLUIR=node79,node80 (nodos que no se deben usar; se pasa como --exclude a los dos trabajos),
#   CLIENTES_PART=intel (clientes en nodos intel, 12 por nodo, en vez de amd), CLIENTES (total de procesos cliente)
set -euo pipefail
MODO="${1:-piloto}"
E9_DIR="$HOME/devac/clusterExperimentos/E9"
export N="${N:-2000}" RATE0="${RATE0:-200}" OP="${OP:-toggle}" WRATE=20
export MODO_RED="${MODO_RED:-repetidor}" EXTRA_ARGS="${EXTRA_ARGS:-}"
GRID="1x1 1x2 2x1 1x4 2x2 4x1 1x8 2x4 4x2 8x1 2x8 4x4 8x2 4x8 8x4 8x8"   # por total de copias, de 1 a 64
if [ "$MODO" = "piloto" ]; then
  # pocos clientes a proposito: cada uno tiene que pedir mucho, y asi se ve hasta donde aguanta uno solo
  NI=3; NA="${NA:-1}"; CLI="${CLIENTES_POR_NODO:-8}"; T="${TIEMPO:-01:30:00}"
  export REPS=1 CONFIGS="${CONFIGS:-1x1 1x2 2x1 2x2 2x4}" STEP=20 STEP_WARMUP=5 MAX_STEPS=12 WINDOW=30
elif [ "$MODO" = "desglose" ]; then
  NI=9; NA="${NA:-2}"; CLI="${CLIENTES_POR_NODO:-32}"; T="${TIEMPO:-02:00:00}"
  if [ "$N" = "10000" ]; then RITMOS="${RITMOS:-200 700}"; else RITMOS="${RITMOS:-200 3000}"; fi
  export REPS="${REPS:-3}" CONFIGS="${CONFIGS:-1x8 8x1 8x8}" STEP=60 STEP_WARMUP=10 MAX_STEPS=1 WINDOW=60
  export EXTRA_ARGS="--desglose $RITMOS $EXTRA_ARGS"
else
  NI=9; NA="${NA:-4}"; CLI="${CLIENTES_POR_NODO:-32}"; T="${TIEMPO:-12:00:00}"
  export REPS="${REPS:-3}" CONFIGS="${CONFIGS:-$GRID}" STEP="${STEP:-30}" STEP_WARMUP=5 MAX_STEPS=14 WINDOW=60
fi
# nodos de copias = el M mas grande; copias por nodo = el K mas grande
read -r MMAX KMAX < <(echo "$CONFIGS" | tr ' ' '\n' | awk -Fx '{if($1>m)m=$1; if($2>k)k=$2} END{print m, k}')
NI=$(( MMAX + 1 ))
export KMAX
export RUN="${MODO}_${MODO_RED}_n${N}_$(date +%Y%m%d_%H%M%S)"    # carpeta de resultados y punto de encuentro
CLIENTES_PART="${CLIENTES_PART:-amd}"
if [ "$CLIENTES_PART" = "intel" ]; then CLI=$(( CLI > 12 ? 12 : CLI )); fi   # un nodo intel tiene 12 nucleos
export NCLI="${CLIENTES:-$(( NA * CLI ))}"
CLI=$(( CLI > NCLI ? NCLI : CLI ))
export CLIENTES_POR_NODO="$CLI"
cd "$E9_DIR"
EXC=""; [ -n "${EXCLUIR:-}" ] && EXC="--exclude=$EXCLUIR"
J1=$(sbatch --parsable --job-name="e9_${MODO}_intel" --partition=intel --nodes="$NI" --ntasks-per-node=1 $EXC \
      --exclusive --time="$T" --output="%x_%j.out" --error="%x_%j.err" --export=ALL,ROLE=intel e9_nodo.sbatch)
EXCL=""; [ "${AMD_EXCLUSIVO:-1}" = "1" ] && EXCL="--exclusive"
# los clientes: NCLI procesos, CLI por nodo, en la particion CLIENTES_PART (el script los llama "amd" siempre)
J2=$(sbatch --parsable --job-name="e9_${MODO}_cli" --partition="$CLIENTES_PART" --ntasks="$NCLI" \
      --ntasks-per-node="$CLI" $EXC $EXCL --time="$T" --output="%x_%j.out" --error="%x_%j.err" \
      --export=ALL,ROLE=amd e9_nodo.sbatch)
echo "corrida $RUN ($MODO_RED): trabajo intel $J1 ($NI nodos: principal + $MMAX x $KMAX copias), clientes $J2 ($NCLI en $CLIENTES_PART, $CLI por nodo)"
echo "configuraciones: $CONFIGS${EXCLUIR:+   (sin los nodos $EXCLUIR)}"
echo "resultados: \$HOME/devac_resultados/e9/$RUN   (principal.log se llena cuando arrancan los dos)"
