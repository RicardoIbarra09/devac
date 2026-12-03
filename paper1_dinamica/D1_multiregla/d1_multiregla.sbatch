#!/usr/bin/env bash
#SBATCH --job-name=p1_d1_multiregla
#SBATCH --array=0-5%32               # 2 escenarios x 3 repeticiones (ver el reparto abajo)
#SBATCH --partition=amd              # Opteron 6274: resultados de red, los tiempos no van al paper
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=2            # un modulo completo del opteron (dos hilos comparten la FPU)
#SBATCH --mem=8G
#SBATCH --time=03:00:00              # ~1,275 cambios con Q completa en cada uno
#SBATCH --output=%x_%A_%a.out
#SBATCH --error=%x_%A_%a.err

set -euo pipefail

# ---------------- Parametros del experimento -------------------
# D1 con politicas de 3 a 5 reglas (las mismas 2,000 reglas de W4-U agrupadas por rol, ver gen_multiregla.py)
DATASET=politicas_w4u_multi_n2000_s1
SCENARIOS=(deactivation mixed)
# los mismos cambios que D1 (1,500 y 5,000 para 2,000 politicas), escalados a las ~510 politicas del
# conjunto: se mueve el mismo volumen de reglas, pero en bloques
CHANGES=(1500 5000)
SCALE="--scale-changes 2000"
CHECK_EVERY="${CHECK_EVERY:-15}"     # ~25 comparaciones contra un build completo por corrida, como en D1
REPS="${REPS:-3}"                    # si cambia, ajusta --array (2 x REPS tareas)
SEED="${SEED:-1}"                    # la repeticion r usa SEED*1000 + r (cambios y louvain), como D1
EXTRA_ARGS="${EXTRA_ARGS:-}"
# ------------------------------------------------------------------------------

export TIMING=0
source "${DEVAC_DIR:-$HOME/devac}/paper1_dinamica/common.sh"
check_env

# Piloto: PILOT=1 REPS=1 sbatch --array=0-1 d1_multiregla.sbatch   (100 cambios sin escalar)
if [ "${PILOT:-0}" = "1" ]; then CHANGES=(100 100); SCALE=""; CHECK_EVERY=25; fi

IDX="${SLURM_ARRAY_TASK_ID:-0}"
check_index "$IDX" $(( 2 * REPS ))
S=$(( IDX / REPS ))
REP=$(( IDX % REPS + 1 ))
SCENARIO="${SCENARIOS[$S]}"

JOB="${SLURM_ARRAY_JOB_ID:-${SLURM_JOB_ID:-local}}"
OUT="$RAW_DIR/d1_multi/$JOB/$DATASET"
mkdir -p "$OUT"
log "D1 multirregla conjunto=$DATASET escenario=$SCENARIO cambios=${CHANGES[$S]} ${SCALE:-sin escalar} rep=$REP"

$RUN python3 "$P1_DIR/D1_exactitud/run_d1.py" \
  --policies "$DEVAC_DIR/experiments/$DATASET.json" \
  --scenario "$SCENARIO" --changes "${CHANGES[$S]}" $SCALE --check-graph-every "$CHECK_EVERY" \
  --seed "$SEED" --rep "$REP" --out-dir "$OUT" $EXTRA_ARGS

log "D1 multirregla $SCENARIO r$REP terminado -> $OUT"
