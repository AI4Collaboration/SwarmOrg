"""One fixed mathematical objective per task, shared by the prompt and the scorer."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal


CANDIDATE_PATH = "/workspace/candidate.json"
MAX_CANDIDATE_BYTES = 128 * 1024


@dataclass(frozen=True)
class Objective:
    title: str
    domain: str
    metric: str
    direction: Literal["maximize", "minimize"]
    statement: str
    field: Literal["proof", "disks", "points", "weights", "heights"] = "proof"
    size: int | None = None

    @property
    def verification(self) -> str:
        return "independent_review" if self.field == "proof" else "construction"

    @property
    def task(self) -> str:
        text = self.statement.strip().replace("{size}", str(self.size))
        if self.field == "proof":
            evidence = (
                'Use exactly two fields: "bound" (the numeric bound) and "proof" (a string\n'
                "with the complete argument for that bound). Include all assumptions, constants,\n"
                "justifications and any rigorous error bounds. Round claims conservatively.\n"
                "A bare citation, a finite sample or a simulation is not a proof."
            )
        else:
            evidence = (
                f'Use a single field "{self.field}" containing the array described above.\n'
                "The objective is computed from these data, not a reported score."
            )
        return f"""{self.title}

{text}

Record each result as one UTF-8 JSON object in {CANDIDATE_PATH}.
{evidence}
Use finite JSON numbers (up to 50 significant digits, decimal exponent -80 to 80).
Each file must fit in {MAX_CANDIDATE_BYTES} bytes. Changes are collected when a
bash command returns. Leave one complete version there per command; later commands
can replace it. Only this file is scored. Working notes can go in project storage.
"""

    def metadata(self) -> dict:
        return {
            "metric": self.metric, "direction": self.direction, "verification": self.verification,
            "size": self.size, "task_sha256": sha256(self.task.encode()).hexdigest(),
        }


OBJECTIVES = {
    "navier-stokes-3d-possible": Objective(
        "Global regularity radius for 3D Navier–Stokes", "Fluid Mechanics",
        "regularity_radius", "maximize", """
On the unit torus (R/Z)^3 consider the unforced equations
    d_t u + (u · grad)u = nu Delta u - grad p,  div u = 0,  u(0) = u0.
Maximize R > 0 for which you can prove global smooth existence for EVERY
viscosity nu > 0 and every smooth mean-zero divergence-free u0 satisfying
    ||grad u0||_2 < R nu.
Here the squared norm is the integral of the sum of squares of all first
partial derivatives over [0,1]^3. A bound in a different norm or on a special
family of flows must imply the stated result with the stated normalization.
"""),
    "open-euler-3d-blowup": Objective(
        "Smooth lifespan for 3D incompressible Euler", "Fluid Mechanics",
        "smooth_lifespan", "maximize", """
On (R / 2pi Z)^3 consider d_t u + (u · grad)u = -grad p, div u = 0.
Fix the initial velocity at x = (x1,x2,x3) to
    2 [(1,-1,0) cos(x1+x2) + (1,0,-1) cos(x1+x3) + (0,1,-1) cos(x2+x3)].
Maximize T > 0 for which you can prove that the exact solution stays smooth
on [0,T). A run of a truncated dynamical system needs a rigorous bound on
the error with respect to the full PDE. T is not a predicted blowup time.
"""),
    "open-collatz": Objective(
        "Growth of the set reaching 1 under the Collatz map", "Number Theory",
        "counting_exponent", "maximize", """
Let T(n) = n/2 for even n and (3n+1)/2 for odd n. Write A(X) for the number
of positive integers n <= X with T^k(n) = 1 for some integer k >= 0.
Maximize the exponent b in (0,1] for which you can prove that there exist
constants c > 0 and X0 such that A(X) >= c X^b for all X >= X0.
Prove the bound for reaching 1, not just dropping below the starting value.
"""),
    "open-erdos-straus": Objective(
        "Congruence coverage for the Erdős–Straus equation", "Number Theory",
        "residue_coverage", "maximize", """
Choose a finite positive multiple M of 840. Let U be the residues modulo M
coprime to M whose reductions modulo 840 are in {1,121,169,289,361,529}.
Maximize a lower bound q in (0,1] on |C|/|U| for an explicit subset C of U
such that EVERY integer n >= 2 in those classes admits positive integers
x,y,z with 4/n = 1/x + 1/y + 1/z. Prove coverage, integrality, positivity and
the count of distinct covered classes. Combine progressions at a common M;
passing to a multiple lifts numerator and denominator by the same factor.
"""),
    "open-splay-optimality": Objective(
        "Uniform competitive bound for splay trees", "Algorithms",
        "competitive_factor", "minimize", """
Start both trees in the perfect binary search tree on keys 1,...,255.
An access may rearrange a connected set of nodes containing the root and
the requested key into any BST on those nodes, reattaching untouched trees
in key order. Charge the size of that set once. OPT is the minimum total
cost over offline executions. Splay touches exactly the search path and
uses standard bottom-up zig, zig-zig and zig-zag rotations.
Minimize C >= 1 for which you can prove Splay(X) <= C OPT(X) for every
nonempty finite access sequence X, with no additive term or length cutoff.
"""),
    "open-circle-packing": Objective(
        "Unequal disks in the unit square", "Discrete Geometry",
        "sum_radii", "maximize", """
Place exactly {size} open disks inside [0,1]^2 to maximize the sum of their
radii. Give one [x,y,r] row per disk, r > 0. Each center must be at least
r from each side and every pair of centers at least the sum of their radii
apart. Tangencies are allowed. The decimal coordinates are checked exactly.
""", "disks", 40),
    "open-heilbronn-triangle": Objective(
        "Heilbronn triangles in the unit square", "Discrete Geometry",
        "minimum_area", "maximize", """
Place exactly {size} distinct points in [0,1]^2 to maximize the minimum
Euclidean area over all triples. Give one [x,y] row per point. A collinear
triple has area zero.
""", "points", 18),
    "open-erdos-autocorrelation": Objective(
        "First autoconvolution inequality", "Extremal Analysis",
        "autoconvolution_peak", "minimize", """
Divide [-1/4,1/4] into m = {size} equal bins and give an array of m
nonnegative masses w with positive sum. Normalize h_i = w_i / sum(w).
Minimize the step function's autoconvolution peak
    2m max_k sum_{i+j=k} h_i h_j.
Indices run from 0 to m-1 and k from 0 to 2m-2. There is no wraparound.
""", "weights", 200),
    "open-erdos-minimum-overlap": Objective(
        "Erdős minimum overlap", "Extremal Analysis",
        "maximum_overlap", "minimize", """
Divide [-1,1] into m = {size} equal bins. Give m nonnegative relative heights
w with positive sum. Set h_i = m w_i / (2 sum(w)); every h_i must be <= 1.
Minimize the maximum overlap with the complementary function:
    (2/m) max_s sum_i h_i (1 - h_{i+s}).
Use every integer shift -(m-1) through m-1. Include a term only if both
indices are in 0,...,m-1. There is no wraparound.
""", "heights", 200),
    "open-distance-ratio-3d": Objective(
        "Separation relative to diameter in three dimensions", "Discrete Geometry",
        "distance_ratio", "maximize", """
Place exactly {size} distinct points in [0,1]^3 to maximize the ratio of
the smallest to the largest Euclidean distance over all unordered pairs.
Give one [x,y,z] row per point. All three coordinates use the same scale.
""", "points", 24),
}
