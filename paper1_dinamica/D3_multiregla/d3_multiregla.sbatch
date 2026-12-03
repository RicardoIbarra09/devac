#!/usr/bin/env bash
#SBATCH --job-name=p1_d3_multiregla
#SBATCH --array=0-39%32              # 4 configuraciones x 10 repeticiones (ver el reparto abajo)
#SBATCH --partition=amd              # Opteron 6274: resultados de red, los tiempos no van al paper
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=2            # un modulo completo del opteron (dos hilos comparten la FPU)
#SBATCH --mem=8G
#SBATCH --time=02:00:00              # ~255 cambios con Q completa en cada uno + reconstrucciones
#SBATCH --output=%x_%A_%a.out
#SBATCH --error=%x_%A_%a.err

set -euo pipefail

# ---------------- Parametros del experimento -------------------
# D3 con politicas de 3 a 5 reglas (las mismas 2,000 reglas de W4-U agrupadas por rol, ver gen_multiregla.py)
DATASET=politicas_w4u_multi_n2000_s1
THRESHOLD="${THRESHOLD:-0.05}"       # el mismo umbral que D3
CONFIGS=(deactivation:rebuild deactivation:norebuild mixed:rebuild mixed:norebuild)
# los cambios de D3 (1,000 desactivaciones y 821 operaciones mixtas para 2,000 politicas) escalados a las
# ~510 politicas del conjunto: el mismo volumen de reglas que entran y salen, pero en bloques
SCALE="--scale-changes 2000"
REPS="${REPS:-10}"                   # si cambia, ajusta tambien --array (4 x REPS tareas)
SEED="${SEED:-1}"                    # la repeticion r usa SEED*1000 + r (cambios y louvain), como D3
EXTRA_ARGS="${EXTRA_ARGS:-}"
# ------------------------------------------------------------------------------

export TIMING=0
source "${DEVAC_DIR:-$HOME/devac}/paper1_dinamica/common.sh"
check_env

# Piloto: PILOT=1 REPS=1 sbatch --array=0-3 d3_multiregla.sbatch   (100 cambios sin escalar)
if [ "${PILOT:-0}" = "1" ]; then SCALE=""; EXTRA_ARGS="--changes 100 $EXTRA_ARGS"; fi

IDX="${SLURM_ARRAY_TASK_ID:-0}"
check_index "$IDX" $(( 4 * REPS ))
C=$(( IDX / REPS ))
REP=$(( IDX % REPS + 1 ))
SCENARIO="${CONFIGS[$C]%%:*}"
MODE="${CONFIGS[$C]##*:}"
if [ "$MODE" = "rebuild" ]; then T="$THRESHOLD"; else T=1e9; fi

JOB="${SLURM_ARRAY_JOB_ID:-${SLURM_JOB_ID:-local}}"
OUT="$RAW_DIR/d3_multi/$JOB/$DATASET"
mkdir -p "$OUT"
log "D3 multirregla conjunto=$DATASET escenario=$SCENARIO $MODE umbral=$T ${SCALE:-sin escalar} rep=$REP"

$RUN python3 "$P1_DIR/run_dynamics.py" \
  --policies "$DEVAC_DIR/experiments/$DATASET.json" \
  --scenario "$SCENARIO" $SCALE --stress-threshold "$T" --tag "$MODE" \
  --seed "$SEED" --rep "$REP" --out-dir "$OUT" $EXTRA_ARGS

log "D3 multirregla $SCENARIO $MODE r$REP terminado -> $OUT"
