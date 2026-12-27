# Sourced by login shells (/etc/profile.d): where to run work, what is
# backed up, and the researcher's open interactive sessions.
case $- in
  *i*)
    cat <<'NOTICE'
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
      homelab_sessions=$(timeout 5 interact -l 2>/dev/null) || homelab_sessions=
      case $homelab_sessions in
        job*) printf '\nYour interactive sessions:\n%s\n' "$homelab_sessions" ;;
      esac
      unset homelab_sessions
    fi
    ;;
esac
