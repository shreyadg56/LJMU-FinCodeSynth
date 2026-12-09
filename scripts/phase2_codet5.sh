#!/usr/bin/env bash
# CodeT5 experiments (Phase 2): final training with the validation-selected learning rate, test predictions,
# scoring and analysis. Usage: scripts/phase2_codet5.sh <lr> <steps>
# FROM=enh resumes at the enhanced-grounding stage (basic models already trained and scored).
# Tuning is run first:  python -m fincode_synth.models.codet5_exp tune --lrs 5e-5 2e-4 5e-4 --steps 300
set -euo pipefail
LR=${1:?learning rate}; STEPS=${2:?steps}
PY=${PY:-.venv-py313/bin/python}
export PYTHONPATH=src TOKENIZERS_PARALLELISM=false
run() { echo "[$(date +%H:%M:%S)] $*"; "$PY" -u -m fincode_synth.models.codet5_exp "$@"; }
run config --lr "$LR" --steps "$STEPS"
if [[ "${FROM:-basic}" == basic ]]; then
run train --grounding basic --lr "$LR" --steps "$STEPS"
run predict --config G-basic --split test
run score --config G-basic --split test > reports/phase2/codet5/score_G-basic.log 2>&1 &
run predict --config F-basic --split test
run score --config F-basic --split test > reports/phase2/codet5/score_F-basic.log 2>&1 &
fi
run train --grounding enh --lr "$LR" --steps "$STEPS"
run predict --config G-enh --split test
run score --config G-enh --split test > reports/phase2/codet5/score_G-enh.log 2>&1 &
run predict --config F-enh --split test
run score --config F-enh --split test > reports/phase2/codet5/score_F-enh.log 2>&1 &
wait
run config --lr "$LR" --steps "$STEPS"
echo "[$(date +%H:%M:%S)] analysis"; "$PY" -m fincode_synth.models.codet5_analysis
