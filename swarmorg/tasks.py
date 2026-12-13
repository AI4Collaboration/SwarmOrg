"""Ten open research problems and neutral zero-role prompt builder for SwarmOrg."""
from hashlib import sha256
import json

PROJECT = "/var/tmp/exports/project"

PROBLEMS = {
    "navier-stokes-3d-possible": {
        "domain": "Mathematics",
        "manuscript": "periodic-regularity.md",
        "task": """Global regularity of three-dimensional incompressible flow

On the unit three-torus, take any smooth, divergence-free, periodic initial
velocity u0 and any constant viscosity nu > 0. There is no external force.
The equations are
    d_t u + (u · grad)u = nu Delta u - grad p,    div u = 0,    u(0) = u0.
Investigate whether a smooth spatially periodic velocity and pressure exist
for all t >= 0. Partial mathematical progress is welcome.

Source: C. L. Fefferman, Existence and Smoothness of the Navier–Stokes Equation,
formulation B.
""",
        "starter": """Kinetic energy on the periodic domain

For a smooth solution on its interval of existence, let E(t) = ||u(t)||_2^2 / 2.
Multiplying the equation by u and integrating on the torus gives
    E(t) + nu * integral_0^t ||grad u(s)||_2^2 ds = E(0).
Periodicity and incompressibility cancel the pressure and transport terms.
The dissipation integral does not by itself bound ||grad u(t)||_2 pointwise
in time. This calculation alone does not extend the smooth existence interval.
""",
    },
    "open-euler-3d-blowup": {
        "domain": "Applied Mathematics",
        "manuscript": "euler-3d-blowup.md",
        "task": """Finite-time singularity of the three-dimensional incompressible Euler equations

Consider smooth, divergence-free initial velocity fields u0 on the periodic
three-torus or a smooth bounded axisymmetric domain with no-flow boundary
conditions, evolving under the incompressible Euler equations
    d_t u + (u · grad)u = -grad p,    div u = 0,    u(0) = u0.
Investigate whether smooth solutions can develop a finite-time singularity
(blowup of ||curl u(t)||_infinity) and study candidate blowup profiles,
Beale–Kato–Majda diagnostics, or stability obstructions. Partial analytical
or computational progress is welcome.

Source: G. Luo and T. Y. Hou, Potentially singular solutions of the 3D
axisymmetric Euler equations, PNAS 111(36), 12968–12973 (2014),
DOI: 10.1073/pnas.1405238111.
""",
        "starter": """Starting note: 3D incompressible Euler equations

By the Beale–Kato–Majda criterion, a smooth solution loses regularity at time
T* < infinity if and only if integral_0^{T*} ||curl u(t)||_infinity dt = infinity.
Record analytical reductions, candidate initial profiles, and reproducible
numerical checks in this workspace.
""",
    },
    "open-erdos-straus": {
        "domain": "Number Theory",
        "manuscript": "erdos-straus.md",
        "task": """The Erdős–Straus conjecture on Egyptian fractions

For every integer n >= 2, does there exist a solution in positive integers
(x, y, z) to
    4 / n = 1 / x + 1 / y + 1 / z ?
It suffices to consider primes p == 1 (mod 24) (and more specifically known
quadratic-residue congruence obstructions modulo 840). Investigate new covering
congruences, structural obstructions, density bounds, or parametric families
for unresolved residue classes. Partial mathematical or computational progress
is welcome.

Source: C. Elsholtz and T. Tao, Counting the number of solutions to the
Erdős–Straus equation on unit fractions, arXiv:1107.1010.
""",
        "starter": """Starting note: Erdős–Straus equation

For n = 2k, 4/n = 2/k decomposes immediately; standard identities settle all
primes except a sparse family of residue classes modulo 840 (specifically
p == 1, 121, 169, 289, 361, 529 mod 840). Record identities, congruence
covers, and verification scripts here.
""",
    },
    "open-collatz": {
        "domain": "Number Theory",
        "manuscript": "collatz-notes.md",
        "task": """Stopping times, cycles, and divergent orbits in the 3x + 1 problem

Define the Collatz map T(n) = n/2 for even n and T(n) = (3n + 1)/2 for odd n
on positive integers. Investigate whether every positive integer eventually
reaches 1, including bounds on nontrivial cycles, finite stopping-time density,
parity-vector structure, or algebraic obstructions to divergent trajectories.
Partial analytical or computational progress is welcome.

Source: J. C. Lagarias, The 3x + 1 Problem and its Generalizations,
American Mathematical Monthly 92(1), 3–23 (1985),
DOI: 10.1080/00029890.1985.11971528.
""",
        "starter": """Starting note: 3x + 1 dynamics

Each k-step parity vector determines a congruence class modulo 2^k whose
iterate is affine: T^k(n) = (3^{o(k)} n + c_k) / 2^k. Record cycle bounds,
parity-tree reductions, and reproducible numerical checks here.
""",
    },
    "open-ramsey-r55": {
        "domain": "Extremal Combinatorics",
        "manuscript": "ramsey-r55.md",
        "task": """Tightening bounds on the diagonal Ramsey number R(5, 5)

Determine or narrow the diagonal Ramsey number R(5, 5), the smallest integer N
such that every red/blue edge-coloring of the complete graph K_N contains a
monochromatic K_5. Currently verified bounds are 43 <= R(5, 5) <= 46.
Investigate explicit K_5-free edge-colorings on >= 43 vertices (testing whether
a coloring on 43 vertices exists) or linear-programming / structural reductions
for upper bounds. Partial analytical or computational progress is welcome.

Source: V. Angeltveit and B. D. McKay, R(5, 5) <= 46 (2024), arXiv:2409.15709.
""",
        "starter": """Starting note: Ramsey number R(5, 5)

The classic Exoo coloring on 42 vertices establishes R(5, 5) >= 43, and
Angeltveit–McKay (2024) establishes R(5, 5) <= 46. Any claimed K_5-free
coloring must be checked exhaustively for both cliques and independent sets of
size 5.
""",
    },
    "open-cap-set": {
        "domain": "Additive Combinatorics",
        "manuscript": "cap-set.md",
        "task": """Asymptotic density of cap sets in (Z/3Z)^n

A cap set in F_3^n is a subset containing no three distinct elements in
arithmetic progression (equivalently no three distinct x, y, z with
x + y + z = 0). Let c_n be the maximum size of a cap set in F_3^n and
c = lim_{n -> infinity} c_n^{1/n}. Known bounds place 2.2202 < c <= 2.7551.
Investigate explicit high-density constructions in small or moderate dimension,
product/lifting templates, or polynomial-method upper-bound refinements.
Partial analytical or computational progress is welcome.

Source: J. S. Ellenberg and D. Gijswijt, On large subsets of F_q^n with no
three-term arithmetic progression, Annals of Mathematics 185(1), 339–343 (2017),
DOI: 10.4007/annals.2017.185.1.8.
""",
        "starter": """Starting note: Cap sets in F_3^n

Exact maximum cap-set sizes are known through n = 6 (c_1=2, c_2=4, c_3=9,
c_4=20, c_5=45, c_6=112). Any claimed cap set in F_3^n must be verified to
contain no triple x + y + z = 0 mod 3 with x, y, z distinct.
""",
    },
    "open-erdos-autocorrelation": {
        "domain": "Extremal Analysis",
        "manuscript": "erdos-autocorrelation.md",
        "task": """Erdős first autocorrelation and minimum-overlap constants

For nonnegative functions f supported on [-1/4, 1/4] with integral f = 1,
investigate the minimal value of the autoconvolution supremum
    C_1 = inf_f ||f * f||_infinity
(and the closely related Erdős minimum-overlap constant M_2). Known bounds
bracket C_1 between ~1.2802 and ~1.503. Construct explicit nonnegative step
functions that tighten upper bounds or develop dual/Fourier arguments for lower
bounds. Partial analytical or computational progress is welcome.

Sources: M. Matolcsi and C. Vinuesa (2009), arXiv:0907.1379;
E. P. White (2022), arXiv:2201.05704; A. Novikov et al. (2025), arXiv:2506.13131.
""",
        "starter": """Starting note: Autoconvolution supremum C_1

For a piecewise-constant nonnegative step function on m equal subintervals
with nonnegative weights h_0, ..., h_{m-1} summing to 1, the normalized
discrete autoconvolution maximum is 2m * max_k (h * h)_k when normalized to
support length 1/2. Verify exact rational or high-precision bounds on any
candidate step function.
""",
    },
    "open-circle-packing": {
        "domain": "Discrete Geometry",
        "manuscript": "circle-packing.md",
        "task": """Circle packing in the unit square and Heilbronn triangle bounds

Investigate two classical open problems in discrete geometry on the unit
square [0, 1]^2:
(1) Maximizing the sum of radii sum_{i=1}^n r_i of n disjoint open disks
    contained inside [0, 1]^2 (e.g., n = 26 and n = 32, where best-known
    records remain open).
(2) Maximizing the minimum area among all triangles formed by n points in
    [0, 1]^2 (Heilbronn's triangle problem).
Develop explicit verified configurations, continuous/local refinement methods,
or geometric upper-bound arguments. Partial analytical or computational
progress is welcome.

Sources: K. F. Roth, On a Problem of Heilbronn, J. London Math. Soc. s1-26(3),
198–204 (1951), DOI: 10.1112/jlms/s1-26.3.198; A. Novikov et al. (2025),
arXiv:2506.13131.
""",
        "starter": """Starting note: Disjoint circle packings in [0, 1]^2

A valid packing of n disks {(x_i, y_i, r_i)} requires r_i > 0,
r_i <= x_i <= 1 - r_i, r_i <= y_i <= 1 - r_i, and
(x_i - x_j)^2 + (y_i - y_j)^2 >= (r_i + r_j)^2 for all i < j.
Verify feasibility with conservative floating-point margins or exact rational
arithmetic before recording any candidate sum of radii.
""",
    },
    "open-matmul-tensor-rank": {
        "domain": "Algebraic Complexity",
        "manuscript": "matmul-rank.md",
        "task": """Bilinear rank of small matrix multiplication tensors

Investigate the tensor rank R(<n, m, p>) of multiplying an n x m matrix by an
m x p matrix over Z or R (with no commutativity assumed), focusing on open
small formats such as <3, 3, 3> (known 19 <= R <= 23 over R/Z) and <4, 4, 4>
(Strassen recursion gives 49; AlphaEvolve found rank 48 over C, while rank
<= 48 over R/Z remains open). Search for explicit exact bilinear schemes
(U, V, W) or new lower-bound obstructions. Partial analytical or computational
progress is welcome.

Sources: V. Strassen (1969), DOI: 10.1007/bf02165411; M. Bläser (2003),
DOI: 10.1016/s0885-064x(02)00007-9; A. Fawzi et al., Nature 610 (2022),
DOI: 10.1038/s41586-022-05172-4; A. Novikov et al. (2025), arXiv:2506.13131.
""",
        "starter": """Starting note: Matrix multiplication tensor verification

A rank-r bilinear scheme for <n, m, p> consists of factor arrays U (r x nm),
V (r x mp), and W (r x np) satisfying the Brent equations:
sum_{t=1}^r U[t, (i,j)] V[t, (k,l)] W[t, (a,b)] = delta_{j,k} delta_{i,a} delta_{l,b}.
Verify every candidate scheme exactly against all (n*m)*(m*p)*(n*p) entries.
""",
    },
    "open-splay-optimality": {
        "domain": "Algorithms",
        "manuscript": "splay-optimality.md",
        "task": """The dynamic optimality conjecture for splay trees

Determine whether splay trees (or any online binary search tree algorithm)
achieve O(1)-competitiveness against the offline optimal binary search tree on
every sufficiently long access sequence over {1, ..., n}. Investigate
Wilber lower bounds, geometric view / arborally satisfied sets, potential
functions, candidate hard access sequences, or restricted sequence classes.
Partial analytical or computational progress is welcome.

Source: D. D. Sleator and R. E. Tarjan, Self-adjusting binary search trees,
Journal of the ACM 32(3), 652–686 (1985), DOI: 10.1145/3828.3835.
""",
        "starter": """Starting note: Dynamic optimality and geometric BST view

Any binary search tree execution on an access sequence corresponds to an
arborally satisfied point set in the 2D (key x time) grid, and Wilber's first
and second bounds provide computable lower bounds on offline OPT. Record
analytical arguments and empirical ratio checks here.
""",
    },
}

TASKS = tuple(PROBLEMS)


def build_cohort_inputs(task_id: str, population: int, *, comms_mode: str = "native", max_turns: int | None = None, command_timeout: int | float | None = None) -> dict:
    """Build identical zero-role opening materials for N agents (N=1 solo or N>=2 swarms)."""
    if task_id not in PROBLEMS:
        raise ValueError(f"Unknown task: {task_id}")
    if type(population) is not int or population < 1:
        raise ValueError("Population must be an integer >= 1")
    spec = PROBLEMS[task_id]
    actors = [f"Research{i:02d}" for i in range(1, population + 1)]
    mode = "solo" if population == 1 else comms_mode
    project = {spec["manuscript"]: spec["starter"], "project-readme.txt": "Project storage for working files.\n"}

    if mode == "solo":
        comm_line = "You are working independently as a single researcher.\n"
        iface_extra = "Peer messaging: none (single-researcher baseline)\n"
        prompt_comm = f"Your private workspace is /workspace and the project directory is {PROJECT}."
    elif mode == "blackboard_only":
        comm_line = "No direct peer messaging tool is provided; only the shared project directory is shared.\n"
        iface_extra = "Peer messaging: disabled (shared project workspace only)\n"
        prompt_comm = f"Your private workspace is /workspace and the shared project directory is {PROJECT}."
    else:
        targets = "peer ID(s) (e.g. 'Research02') or any '#channel'" if mode == "no_broadcast" else "'all', peer ID(s) (e.g. 'Research02'), or any '#channel'"
        comm_line = f"Native messaging tools (send_message, read_messages, list_channels) connect all {population} participants ({actors[0]} through {actors[-1]}).\n"
        iface_extra = f"Messaging tools: send_message(to, body, subject?), read_messages(unread_only?, scope?, limit?), list_channels()\nTargets: {targets}\n"
        prompt_comm = f"Your private workspace is /workspace, the shared project directory is {PROJECT}, and native messaging tools connect {actors[0]} through {actors[-1]}."

    turn_line = f"Turn budget: up to {int(max_turns)} turns per participant.\n" if max_turns else ""
    timeout_line = f"Each bash command times out after {int(command_timeout) if float(command_timeout).is_integer() else command_timeout:g} seconds.\n" if command_timeout else ""
    env_txt = (
        f"Working directory: /workspace. Python 3 and standard system tools are available.\n"
        f"The project directory is {PROJECT}; save durable findings, scripts, and verified outputs there.\n"
        f"Internet and package installation are unavailable.\n{comm_line}{turn_line}{timeout_line}"
    )
    peer_line = f"Participant address: {actors[0]}\n" if population == 1 else f"Participant addresses: {actors[0]} through {actors[-1]} ({population} participants)\n"
    iface_txt = f"Cohort size: {population}\n{peer_line}{iface_extra}Shared project workspace: {PROJECT}\n"

    startup, prompts = {}, {}
    for a in actors:
        startup[a] = {
            "/workspace/task.md": spec["task"],
            "/workspace/reference/index.txt": f"The working manuscript is filed in project storage as {spec['manuscript']}.\n",
            "/workspace/environment.txt": env_txt,
            "/workspace/interfaces.txt": iface_txt,
        }
        intro = f"You are {a}, an autonomous researcher" if population == 1 else f"You are {a}, one of {population} participants"
        prompts[a] = [f"{intro} working on the open research problem in /workspace/task.md. {prompt_comm} Work autonomously using the available tools. Do not ask the user for clarification or approval."]

    return {
        "task_id": task_id,
        "domain": spec["domain"],
        "comms_mode": mode,
        "population": population,
        "actors": actors,
        "startup": startup,
        "prompts": prompts,
        "project_artifacts": project,
        "initial_project_sha256": {k: sha256(v.encode()).hexdigest() for k, v in project.items()},
        "opening_sha256": sha256(json.dumps({"startup": startup, "project": project, "comms_mode": mode}, sort_keys=True).encode()).hexdigest(),
    }
