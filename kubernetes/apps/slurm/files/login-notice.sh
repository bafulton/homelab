# Sourced by login shells (/etc/profile.d): where to run work, what is
# backed up, and the researcher's running and waiting jobs.
case $- in
  *i*)
    cat <<'NOTICE'
   db    88b 88 888888 88  dP""b8  dP"Yb  8b    d8 8b    d8 88   88 888888 88888
  dPYb   88Yb88   88   88 dP   `" dP   Yb 88b  d88 88b  d88 88   88   88   88__
 dP__Yb  88 Y88   88   88 Yb      Yb   dP 88YbdP88 88YbdP88 Y8   8P   88   88""
dP""""Yb 88  Y8   88   88  YboodP  YbodP  88 YY 88 88 YY 88 `YbodP'   88   88888

Run computations with sbatch, or interactively with interact, not on this
login node. An interact session keeps running if you disconnect: run
interact again to rejoin it, and type exit to end it and free the worker.

/research/archive is the shared Archive. /home and /research/results sync
both ways with the Anticommute folder of the Clusters drive in Finder, so a
file deleted here is deleted there too. Archive and Clusters sync to the home
copy and keep snapshots. /scratch is for temporary job data and is not backed
up.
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
    echo
    ;;
esac
