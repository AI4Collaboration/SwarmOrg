FROM python:3.12-slim AS research

RUN apt-get update && apt-get install -y --no-install-recommends \
        git gcc g++ make time procps util-linux coreutils ca-certificates bc \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        numpy==2.5.5 scipy==1.18.1 sympy==1.14.0 networkx==3.7 mpmath==1.3.0 \
        matplotlib==3.11.2 pulp==4.3.1 z3-solver==5.5.0.0 python-sat==1.9.dev27 \
        pandas==3.1.2 graphviz==0.21 colorama==0.4.6

# SciPy's bundled HiGHS sizes its own pool from the host CPU count, independently
# of OMP/BLAS. Set its default before the wrapper applies explicit user options.
# Fail the build on wrapper drift instead of silently losing the per-process default.
RUN wrapper="$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/scipy/optimize/_highspy/_highs_wrapper.py" \
    && test "$(grep -Fxc '    highs_options = _h.HighsOptions()' "$wrapper")" = 1 \
    && sed -i '/^    highs_options = _h\.HighsOptions()$/a\    highs_options.threads = 1' "$wrapper" \
    && grep -Fqx '    highs_options.threads = 1' "$wrapper"

ENV OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    NPY_DISABLE_CPU_FEATURES="X86_V3,X86_V4,AVX512_ICL,AVX512_SPR" \
    MPLBACKEND=Agg

FROM research AS benchmarks
COPY .benchmarks/public /opt/swarmorg/benchmarks
RUN chmod -R a-w /opt/swarmorg/benchmarks
