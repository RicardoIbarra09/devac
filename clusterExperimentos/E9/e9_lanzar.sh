#!/usr/bin/env bash
# e9_lanzar.sh intel|amd -- corre dentro de cada trabajo de Slurm (lo llama e9_nodo.sbatch).
set -euo pipefail
ROLE="$1"
export PIN_CORE=0 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
export E8_IFACE="${E8_IFACE:-ib0}"      # red InfiniBand; si el nodo no la tiene, se usa el nombre del nodo
source "$HOME/devac/clusterExperimentos/E1/common.sh"
check_env
S="$HOME/devac/clusterExperimentos/E9/run_e9.py"
C="$HOME/devac/clusterExperimentos/E8/run_e8.py"
OUT="$RESULTS_DIR/e9/$RUN"
RDV="$OUT/rdv"
mkdir -p "$OUT" "$RDV" "$AGG_DIR/e9"
NODES=($(scontrol show hostnames "$SLURM_JOB_NODELIST"))
for h in "${NODES[@]}"; do
  srun --nodes=1 --ntasks=1 -w "$h" --overlap \
    bash -c 'echo "$(hostname): $(grep -m1 "model name" /proc/cpuinfo | cut -d: -f2) | $(nproc) CPUs | ib0: $(ip -4 -o addr show ib0 2>/dev/null | awk "{print \$4}")"'
done

if [ "$ROLE" = "intel" ]; then
  PRIM="${NODES[0]}"
  COPIAS=("${NODES[@]:1}")
  NCOP=${#COPIAS[@]}
  log "E9 $RUN modo=$MODO_RED n=$N reps=$REPS configs=[$CONFIGS] principal=$PRIM nodos=${COPIAS[*]} (hasta $KMAX copias c/u) clientes_esperados=$NCLI commit=$DEVAC_COMMIT"
  srun --nodes=1 --ntasks=1 -w "$PRIM" --overlap --cpu-bind=none \
    python3 "$S" principal --rendezvous "$RDV" --out-dir "$OUT" --modo "$MODO_RED" --configs $CONFIGS \
    --n "$N" --reps "$REPS" --clients "$NCLI" --step "$STEP" --step-warmup "$STEP_WARMUP" --max-steps "$MAX_STEPS" \
    --rate0 "$RATE0" --window "$WINDOW" --wrate "$WRATE" --op "$OP" $EXTRA_ARGS > "$OUT/principal.log" 2>&1 &
  PID_PRIM=$!
  # un proceso "nodo" por nodo, con todos los CPUs del nodo: fija cada copia en su propio nucleo fisico
  srun --nodes="$NCOP" --ntasks="$NCOP" --ntasks-per-node=1 --cpus-per-task="${SLURM_CPUS_ON_NODE:-24}" \
    --cpu-bind=none -w "$(IFS=,; echo "${COPIAS[*]}")" --overlap \
    python3 "$S" nodo --rendezvous "$RDV" --modo "$MODO_RED" --por-nodo "$KMAX" > "$OUT/nodos.log" 2>&1 &
  PID_NOD=$!
  tail -f "$OUT/principal.log" --pid=$PID_PRIM &
  wait $PID_PRIM || log "el principal termino con error"
  sleep 15
  kill $PID_NOD 2>/dev/null || true
  cp "$OUT"/e9_*_n"${N}"_* "$AGG_DIR/e9/" 2>/dev/null || true
  log "E9 $RUN terminado -> $OUT"
else
  log "E9 $RUN clientes: ${NODES[*]} x$CLIENTES_POR_NODO; esperando al principal"
  srun --ntasks="$SLURM_NTASKS" --overlap python3 "$C" cliente --rendezvous "$RDV" > "$OUT/clientes.log" 2>&1 || true
  log "E9 $RUN clientes terminados"
fi
