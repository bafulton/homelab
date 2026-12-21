# Sourced by login shells (/etc/profile.d): a reminder of what is backed up.
case $- in
  *i*)
    cat <<'NOTICE'
Nothing in /home, /research/results or /scratch is backed up. /home and
/research/results persist; /scratch is for temporary files. Keep a copy of
anything you cannot regenerate.
NOTICE
    ;;
esac
