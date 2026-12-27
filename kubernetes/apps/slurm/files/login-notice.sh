# Sourced by login shells (/etc/profile.d): where to run work, what is
# backed up, and the researcher's running and waiting jobs.
case $- in
  *i*)
    cat <<'NOTICE'
                  888    d8b                                                       888
                  888    Y8P                                                       888
                  888                                                              888
 8888b.  88888b.  888888 888  .d8888b .d88b.  88888b.d88b.  88888b.d88b.  888  888 888888 .d88b.
    "88b 888 "88b 888    888 d88P"   d88""88b 888 "888 "88b 888 "888 "88b 888  888 888   d8P  Y8b
.d888888 888  888 888    888 888     888  888 888  888  888 888  888  888 888  888 888   88888888
888  888 888  888 Y88b.  888 Y88b.   Y88..88P 888  888  888 888  888  888 Y88b 888 Y88b. Y8b.
"Y888888 888  888  "Y888 888  "Y8888P "Y88P"  888  888  888 888  888  888  "Y88888  "Y888 "Y8888

Run computations with sbatch, or interactively with interact, not on this
login node. An interact session keeps running if you disconnect: run
interact again to rejoin it, and type exit to end it and free the worker.

/research/archive is shared by all researchers. Changes sync to the home
Archive. Use /scratch for temporary job data.

Nothing in /home, /research/results or /scratch is backed up. /home and
/research/results persist; /scratch is for temporary files. Keep a copy of
anything you cannot regenerate.
NOTICE
    # A slow or unreachable controller must not hold up the login.
    if [ -z "${SLURM_JOB_ID:-}" ]; then
      homelab_jobs=$(timeout 5 squeue --me --noheader --sort=i \
        --format='%i|%j|%T|%L|%r' 2>/dev/null) || homelab_jobs=
      if [ -n "$homelab_jobs" ]; then
        printf '\nYour jobs (see them any time with: squeue --me):\n'
        printf '%s\n' "$homelab_jobs" | while IFS='|' read -r id name state left reason; do
          case $state in
            RUNNING) status="running, $left left" ;;
            PENDING) status="waiting to start ($reason)" ;;
            *) status=$(printf '%s' "$state" | tr '[:upper:]' '[:lower:]') ;;
          esac
          if [ "$name" = interact ]; then
            printf '  job %s: interact session, %s. Rejoin with: interact -j %s\n' "$id" "$status" "$id"
          else
            printf '  job %s: %s, %s\n' "$id" "$name" "$status"
          fi
        done
      fi
      unset homelab_jobs
    fi
    ;;
esac
