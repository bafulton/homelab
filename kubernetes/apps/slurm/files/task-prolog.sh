#!/bin/sh
# Slurm TaskProlog: runs as the job's user before each task, with the task's
# environment, and every "export NAME=value" line it prints is set in that
# task. Math libraries default to one thread per process, so a job that runs
# one process per CPU (a multiprocessing pool, a job array, srun -n) never
# starts a thread per CPU in each of them. A job that sets one of these
# itself keeps its own value.
for var in OMP_NUM_THREADS OPENBLAS_NUM_THREADS MKL_NUM_THREADS; do
  eval "set=\${$var+x}"
  [ -n "$set" ] || echo "export $var=1"
done
