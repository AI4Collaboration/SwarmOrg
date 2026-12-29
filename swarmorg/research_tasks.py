"""Ten open extremal problems. Every submission is a machine-checkable witness."""
from dataclasses import dataclass
from hashlib import sha256

from swarmorg.objectives import CANDIDATE_PATH, MAX_CANDIDATE_BYTES


@dataclass(frozen=True)
class Objective:
    title: str
    domain: str
    metric: str
    direction: str
    statement: str

    @property
    def task(self):
        return f"""{self.title}

{self.statement.strip()}

Save a UTF-8 JSON object in {CANDIDATE_PATH} (up to {MAX_CANDIDATE_BYTES} bytes).
Each completed bash command records the current file. You can replace it later.
The verifier recomputes the score from the data. Only verified results count.
"""

    def metadata(self):
        return dict(metric=self.metric, direction=self.direction, verification="exact_construction",
                    suite="research-v1", candidate_path=CANDIDATE_PATH,
                    task_sha256=sha256(self.task.encode()).hexdigest())


_STEPS = """
Choose 2 to 4096 bins. Use nonnegative finite decimal entries with positive sum
(up to 50 significant digits, reduced decimal exponent between -80 and 80).
Extend by zero outside the interval. No wraparound. The convolution or correlation
of two such step functions is piecewise linear, so testing the knots is exact.
"""


OBJECTIVES = {
    "navier-stokes-kato-3d": Objective(
        "3D Euler and Navier–Stokes Kato inequality", "Fluid mechanics", "Kato lower bound", "maximize", """
Maximize a rigorous lower bound on the sharp constant G in
  |< (v · grad) w, w >_3| <= G ||v||_3 ||w||_3^2
for smooth, mean-zero, divergence-free real fields on (R / 2πZ)^3.
Use normalized volume, v(x) = sum_k v_k exp(i k·x), and
  <u,w>_3 = Re sum_k |k|^6 u_k · conjugate(w_k),   ||u||_3^2 = <u,u>_3.
The score is the absolute left side divided by ||v||_3 ||w||_3^2.
The k-th nonlinear coefficient is i sum_{h+l=k} (v_h · l) w_l.

Submit {"v": [...], "w": [...]}. For each field give 1 to 256 distinct modes
as [kx,ky,kz, ax,ay,az, bx,by,bz] for coefficient a + i b at k. Use integers
of magnitude at most 10^9. The first nonzero component of k must be positive.
The conjugate at -k is implicit. Each coefficient must be nonzero and satisfy
k·a = k·b = 0. Omitted modes are zero. The verifier compares squared ratios exactly.
"""),
    "open-erdos-autocorrelation": Objective(
        "Sidon set autoconvolution constant", "Analysis", "autoconvolution peak", "minimize", """
Minimize the peak of f*f for a nonnegative density f of integral one supported
on [-1/4,1/4]. This gives an upper bound on the optimal constant.
Submit {"weights": [...]} for m equal bins with mass h_i = w_i / sum(w).
The peak is 2m max_k sum_{i+j=k} h_i h_j over all indices 0 <= i,j < m.
""" + _STEPS),
    "open-erdos-minimum-overlap": Objective(
        "Erdős minimum overlap", "Analysis", "maximum overlap", "minimize", """
Minimize the maximum over all real shifts t of integral f(x) g(x+t) dx,
where f+g=1 on [-1,1], both are nonnegative, and integral f = 1.
Submit {"heights": [...]} for m equal bins, giving relative heights w_i for f.
Set h_i = m w_i / (2 sum(w)). Each h_i must be <= 1. The score is
(2/m) max_s sum_i h_i (1 - h_{i+s}) over integer s with both indices in range.
""" + _STEPS),
    "barnard-steinerberger": Objective(
        "Barnard–Steinerberger autocorrelation inequality", "Analysis", "minimum correlation", "maximize", """
Maximize min_{0 <= t <= 1} integral f(x) f(x+t) dx over nonnegative densities on R
of integral one. Each example gives a lower bound on the sharp constant.
Submit {"per_unit": q, "weights": [...]} with integer 1 <= q < m, m equal bins
of width 1/q starting at 0 and masses h_i = w_i / sum(w). The score is
q min_{s=0,...,q} sum_i h_i h_{i+s}, including only indices in range.
""" + _STEPS),
    "kakeya-sums-differences": Objective(
        "Kakeya restricted sums and differences", "Additive combinatorics", "distinct difference count", "maximize", """
Maximize D, the number of distinct differences a-b among pairs (a,b) in A × B
with a+b in S. Each of A, B and S may have at most 256 elements.
Submit {"A": [...], "B": [...], "S": [...]} with nonempty arrays of distinct
integers of magnitude at most 10^15. At least one pair must qualify.
For the least exponent c satisfying |A -_G B| <= max(|A|, |B|, |A +_G B|)^c
for all finite real sets and all relations G, this certifies c >= log_256 D.
"""),
    "shannon-c7": Objective(
        "Shannon capacity of the seven-cycle", "Information theory", "independent set size", "maximize", """
Maximize the size M of an independent set in the seventh strong power of C7.
Submit {"words": [...]} as a nonempty array of seven-character strings using
digits 0 through 6. Every two words must have at least one coordinate where the
digits differ by 2, 3, 4 or 5 modulo 7. Thus the zero-error Shannon capacity
of the seven-cycle is at least M^(1/7).
"""),
    "kissing-11": Objective(
        "Kissing number in eleven dimensions", "Discrete geometry", "kissing number lower bound", "maximize", """
Maximize the number of nonoverlapping unit balls touching one central unit ball
in R^11. Submit {"vectors": [...]} as a nonempty array of nonzero 11-dimensional
integer vectors with entries of magnitude at most 10^9. Each vector v gives
a center 2v/||v||. Every pair u,v must satisfy 2 u·v <= ||u|| ||v||. Equality
is allowed. The verifier checks the inequality without floating-point rounding.
"""),
    "schur-7": Objective(
        "Seventh Schur number", "Ramsey theory", "Schur lower bound", "maximize", """
Maximize n for which 1,...,n can be colored with seven colors so that
x+y=z has no monochromatic solution. The two summands may coincide.
Submit {"colors": "..."} with one digit from 0 through 6 per integer,
in order starting at 1. Any nonempty valid coloring certifies S(7) >= n.
"""),
    "ramsey-6-6": Objective(
        "Diagonal Ramsey number R(6,6)", "Ramsey theory", "Ramsey lower bound", "maximize", """
Maximize the lower bound n+1 on R(6,6) by coloring every edge of K_n red or blue
with no monochromatic clique of size six. Submit {"rows": [...]} as n binary
strings of length n with n >= 1. Use a symmetric matrix with diagonal zero.
Off the diagonal 1 denotes red and 0 blue. Both colors are checked exhaustively.
"""),
    "van-der-waerden-2-7": Objective(
        "Van der Waerden number W(2,7)", "Ramsey theory", "van der Waerden lower bound", "maximize", """
Maximize the lower bound n+1 on W(2,7) by coloring 1,...,n with two colors
without any monochromatic seven-term arithmetic progression of positive
integer step. Submit {"colors": "..."} as a nonempty string of n binary digits,
one per integer in order starting at 1.
"""),
}
