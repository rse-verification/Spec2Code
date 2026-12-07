#!/usr/bin/env bash

set -e
cd "$(dirname "$0")"

bash data-flow-check.sh --folder ../case_studies/simple --modname simple
bash control-flow-check.sh --folder ../case_studies/simple --modname simple

bash data-flow-check.sh --folder ../case_studies/simple_f --modname simple
bash control-flow-check.sh --folder ../case_studies/simple_f --modname simple
