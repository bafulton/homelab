# Sourced by login shells (/etc/profile.d): where to run work and what is
# backed up.
case $- in
  *i*)
    cat <<'NOTICE'
Run computations with sbatch or srun, not on this login node.

/research/archive is shared by all researchers. Changes sync to the home
Archive. Use /scratch for temporary job data.

Nothing in /home, /research/results or /scratch is backed up. /home and
/research/results persist; /scratch is for temporary files. Keep a copy of
anything you cannot regenerate.
NOTICE
    ;;
esac
