# Build both roles from the same recipe, keeping Slinky's entrypoints and MPI.
ARG ROLE=login
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
FROM ghcr.io/slinkyproject/login:26.05-ubuntu26.04 AS login
# Local accounts are maintained by apply-accounts.sh. Unconfigured sssd
# would otherwise fail repeatedly under supervisord.
RUN rm /etc/supervisor/conf.d/sssd.conf

FROM ghcr.io/slinkyproject/slurmd:26.05-ubuntu26.04 AS worker

FROM ${ROLE}
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential git gfortran cmake pkg-config libopenmpi-dev \
        python3-pip python3-venv python3-dev python3-numpy python3-scipy \
        libopenblas-dev liblapack-dev libgsl-dev libhdf5-dev \
        rsync curl wget unzip jq vim nano tmux htop time numactl perl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /uvx /usr/local/bin/

# Slinky ships libslurm but omits seff and its Perl bindings. Build just
# those bindings against the installed library, without Ubuntu's Slurm.
COPY install-seff.sh seff.sha256 /tmp/
RUN sh /tmp/install-seff.sh && rm /tmp/install-seff.sh /tmp/seff.sha256

# Slurm initializes at Perl import time, even during a syntax check.
RUN printf 'ClusterName=test\nSlurmctldHost=localhost\n' > /tmp/check-slurm.conf \
    && SLURM_CONF=/tmp/check-slurm.conf perl -c /usr/local/bin/seff \
    && rm /tmp/check-slurm.conf

# Exercise the tools without a controller, GPU or running MPI cluster.
RUN uv --version && rsync --version >/dev/null \
    && python3 -c 'from scipy.linalg import solve; import numpy as np; assert np.allclose(solve(np.eye(2), [1, 2]), [1, 2])' \
    && python3 -m venv /tmp/check-venv && /tmp/check-venv/bin/pip --version \
    && pkg-config --exists gsl hdf5 openblas lapack \
    && printf '#include <mpi.h>\nint main(void) { return MPI_Finalize(); }\n' | mpicc -x c - -o /tmp/check-mpi \
    && rm -rf /tmp/check-venv /tmp/check-mpi

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends environment-modules \
    && rm -rf /var/lib/apt/lists/*
COPY modules/ /etc/environment-modules/modules/
RUN bash -lc 'module load single-threaded && test "$OPENBLAS_NUM_THREADS" = 1 && module unload single-threaded'
