# Build the three roles from the same recipe, keeping Slinky's entrypoints and
# MPI. login and worker get the research tools; controller does not.
ARG ROLE=login
FROM ghcr.io/astral-sh/uv:0.14.0 AS uv
# Local accounts are maintained by apply-accounts.sh (jobs resolve theirs
# through nss_slurm). Unconfigured sssd would otherwise fail repeatedly under
# supervisord.
FROM ghcr.io/slinkyproject/login:26.05-ubuntu26.04 AS login-base
RUN rm /etc/supervisor/conf.d/sssd.conf

FROM ghcr.io/slinkyproject/slurmd:26.05-ubuntu26.04 AS worker-base
RUN rm /etc/supervisor/conf.d/sssd.conf

# slurmctld loads every MPI plugin the packages ship, and the pmix ones need
# the PMIx library, which only Slinky's slurmd image carries.
FROM ghcr.io/slinkyproject/slurmctld:26.05-ubuntu26.04 AS controller
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends libpmix2t64 \
    && rm -rf /var/lib/apt/lists/* \
    && rm /etc/supervisor/conf.d/sssd.conf \
    && ldconfig -p | grep -q 'libpmix\.so\.2 '
# Only so that ${ROLE}-base resolves for every role; the controller never
# reaches the research stage.
FROM controller AS controller-base

FROM ${ROLE}-base AS research
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential git gfortran cmake pkg-config libopenmpi-dev \
        python3-pip python3-venv python3-dev python3-numpy python3-scipy \
        libopenblas-dev liblapack-dev libgsl-dev libhdf5-dev \
        rsync curl wget unzip jq vim nano tmux htop time numactl environment-modules \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /uvx /usr/local/bin/

# JupyterLab in its own environment, over the system NumPy and SciPy, for the
# jupyterlab wrapper. Researchers' own venvs join it as kernels via ipykernel.
# renovate: datasource=pypi depName=jupyterlab
ARG JUPYTERLAB_VERSION=4.7.0
RUN uv venv --python /usr/bin/python3 --system-site-packages /opt/jupyterlab \
    && uv pip install --no-cache --python /opt/jupyterlab/bin/python \
        "jupyterlab==${JUPYTERLAB_VERSION}"

# Exercise the tools without a controller, GPU or running MPI cluster.
RUN uv --version && rsync --version >/dev/null \
    && python3 -c 'from scipy.linalg import solve; import numpy as np; assert np.allclose(solve(np.eye(2), [1, 2]), [1, 2])' \
    && python3 -m venv /tmp/check-venv && /tmp/check-venv/bin/pip --version \
    && /opt/jupyterlab/bin/python -c 'import jupyterlab, ipykernel, numpy' \
    && pkg-config --exists gsl hdf5 openblas lapack \
    && printf '#include <mpi.h>\nint main(void) { return MPI_Finalize(); }\n' | mpicc -x c - -o /tmp/check-mpi \
    && rm -rf /tmp/check-venv /tmp/check-mpi

COPY modules/ /etc/environment-modules/modules/
COPY --chmod=0755 bin/interact bin/jupyterlab /usr/local/bin/
RUN bash -lc 'module load single-threaded && test "$OPENBLAS_NUM_THREADS" = 1 && module unload single-threaded' \
    && interact -h >/dev/null && jupyterlab -h >/dev/null

FROM research AS login
FROM research AS worker

FROM ${ROLE}
