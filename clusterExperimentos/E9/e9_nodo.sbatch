#!/usr/bin/env bash
# No se manda directo: lo manda e9_enviar.sh (que pone ROLE, RUN y los parametros).
set -euo pipefail
bash "$HOME/devac/clusterExperimentos/E9/e9_lanzar.sh" "$ROLE"
