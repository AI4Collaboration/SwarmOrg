FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc g++ make time procps util-linux coreutils ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        numpy scipy sympy networkx mpmath matplotlib pulp z3-solver python-sat \
        pandas graphviz colorama

COPY .benchmarks/public /opt/swarmorg/benchmarks
RUN chmod -R a-w /opt/swarmorg/benchmarks

ENV OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    MPLBACKEND=Agg
