# Research questions and measures of progress

The [ten tasks](../config.json) are open-ended construction problems. A researcher chooses the method and can improve a valid result throughout the run. A finite submission yields a certified bound. Solving the corresponding optimization problem would also require a matching bound in the opposite direction.

The sources below distinguish a mathematical problem from our representation and choice of parameters. A paper on a problem family does not establish that its authors studied our exact instance. A better run can improve on its own previous best while remaining below the published frontier.

## Common measurement

Let $q(x)$ be the [host score](../swarmorg/research_scoring.py) of a verified construction. Set $s=1$ for maximization and $s=-1$ for minimization. At budget $b$, $B_N(b)$ is the best verified score in one run at size $N$ up to that point, in the original units.

- **Progress within one run** is $s[B_N(b)-B_N(b_0)]$. Use the first valid score or a specified earlier checkpoint as the reference. Track the time of first success and each strict improvement. The first valid score starts the curve. A further submission counts as a record only if its verified score improves.
- **Uplift over a baseline** is $s[B_N(b)-B_R(b)]$ for the same problem, model, seed and settings. The [formal report](../swarmorg/research_report.py) separates the single-agent baseline $R=1$ from comparisons with smaller swarms $R>1$. For a relative change, divide the signed difference by the absolute reference score and multiply by 100. If the reference is zero, report the absolute difference only. A missing result is a separate outcome.
- **Size ratios** for positive scores are $B_N/B_R$ for maximization and $B_R/B_N$ for minimization. A value above one favors the larger team. Nonpositive scores retain their absolute comparisons. For example, a radius change from 0.125 to 0.120 gives a ratio of 1.04167 and a 4% decrease. Percentage change and ratio have different denominators for minimization.
- **Budget matching** uses separate prefixes for elapsed time, cumulative reported tokens and total responses. Use the smaller observed budget of the pair on the chosen axis and compare the last verified best at or before that cutoff. Token counts include input, cached input counted once, and output. Report each full run separately. Equal per-member turns give larger teams more aggregate work. Do not add raw gains across tasks.
- **Remaining room** is tested by verifying a separate construction with a score ratio of at least 1.03 against the single calibration run’s best result. An outside construction is never a swarm observation or an estimate of expected uplift. The [current selection](research.md#how-we-chose-the-problems) uses the same within-run checkpoints for every candidate. Cross-size results play no role in eligibility or ordering.

The formulas below describe the score before any stated conservative rounding. Increasing a lower bound or decreasing an upper bound counts as progress. Every comparison uses the submitted representation and the same [verifier](../swarmorg/continuous.py).

## 1. Three-dimensional Navier–Stokes

**Question.** At prescribed enstrophy, how large can the instantaneous enstrophy growth rate of an unforced incompressible flow be? [Ayala and Protas](https://arxiv.org/abs/1605.05742) study this variational problem and discuss global versus local maximizers. Here the domain is the periodic cube of side $2\pi$ with normalized volume, viscosity $0.01$ and initial enstrophy $1/2$. A result describes an initial field. It cannot resolve global regularity.

**Submission and measurement.** Choose the frequencies and complex coefficients of a mean-zero, divergence-free Fourier field. The host adds conjugate modes. Let $A$ be the sum of squared coefficient norms weighted by $|k|^2$, $B$ the corresponding sum with weights $|k|^4$, and $T$ the cubic stretching term summed over all interacting triads. After normalization and choosing the better sign of the field, maximize $|T|/A^{3/2}-B/(100A)$. The first term is rounded down to 24 decimals. A higher certified rate can come from a different mode set or improved coefficients on the same modes.

## 2. Heilbronn triangles in a square

**Question.** How large can the least triangle area be among 20 points in the unit square? [Monji, Modir and Kocuk](https://arxiv.org/abs/2512.14505) study global optimization for this family. The [H(20) record](https://leapsinbounds.org/constants/heilbronn-square-20/) gives distinct lower and upper bounds for this size.

**Submission and measurement.** Submit 20 distinct points. Maximize the minimum of $|\det(p_j-p_i,p_k-p_i)|/2$ over all 1,140 triples. The host uses exact determinants. A single collinear triple makes the score zero. Raising the smallest area improves the lower bound.

## 3. Star discrepancy of 100 points

**Question.** Which 100 points in the unit square approximate uniform area most accurately on every rectangle anchored at the origin? [Clément et al.](https://arxiv.org/abs/2407.11533) report constructions at this size using permutation selection and coordinate optimization.

**Submission and measurement.** Minimize the supremum of the absolute difference between the fraction of points in $[0,u)\times[0,v)$ and $uv$. The host evaluates both sides of every jump on the coordinate grid, including the outer boundary. Reducing the worst counting error tightens the upper bound on minimum star discrepancy.

## 4. Komlós discrepancy constant

**Question.** How large a discrepancy can a matrix force even under the best choice of column signs? [Kunisky](https://arxiv.org/abs/2111.02974) gives explicit constructions. The [C24a bounds](https://teorth.github.io/optimizationproblems/constants/24a.html) concern the sharp universal constant. Our finite search supplies lower bounds on that constant.

**Submission and measurement.** Submit a nonzero real square matrix $A$ of size $2\le n\le18$. Maximize $\min_{\epsilon\in\{-1,1\}^n}\|A\epsilon\|_\infty/\max_j\|A_{:j}\|_2$. The verifier uses the largest column norm as a common scaling factor, exhausts $2^{n-1}$ sign choices by global sign symmetry and rounds the result down to 24 decimal places. A team can change the dimension, support or entries of the matrix.

## 5. Centered Hardy–Littlewood maximal constant

**Question.** What is the sharp weak $(1,1)$ constant of the centered maximal operator over axis-parallel squares in the plane? See [Tomar's preprint](https://hexagonmath.org/pdf/2611.00479v1) and the [C47a bounds](https://teorth.github.io/optimizationproblems/constants/47a.html). The choice of squares and centering matters.

**Submission and measurement.** Submit up to 128 positive point masses and up to 4,096 subsets. The host includes singletons. For a subset of mass $S$, intersect squares of half-side $\sqrt S/2$ around its atoms, rounding the half-side down. Each point of the intersection is a center attaining average at least one. Maximize the exact union area of these rectangles divided by total mass. This is a certified lower bound. Changing the atoms or certifying more of the level set can raise it. A certificate improvement alone need not imply a better underlying measure.

## 6. Dispersion of 50 points

**Question.** How small can the largest empty axis-aligned rectangle be among 50 points in the unit square? [Kritzinger and Wiart](https://arxiv.org/abs/2007.02297) study the planar minimum-dispersion problem. We fix the size at 50 and use ordinary boundaries, without periodic wrapping.

**Submission and measurement.** Submit 50 distinct points. For each pair of vertical boundaries from the point coordinates or the square edges, use the largest vertical gap between points strictly inside that strip, including gaps to the edges. Minimize the maximum width times gap. A boundary point is allowed. This upper bound concerns empty area anywhere in the square, a different objective from error on anchored rectangles.

## 7. Covering a square with 31 equal disks

**Question.** What is the least common radius for 31 disks whose union contains the unit square? [Tarnai and Gáspár](https://www.e-periodica.ch/cntmng?pid=edm-001%3A1995%3A50%3A%3A209) study equal-circle covering. The [31-disk instance](https://minmaxarena.com/en/problems/circles-covering-a-square/p73-n31-v1) records explicit layouts.

**Submission and measurement.** Submit 31 distinct centers. Minimize the maximum, over the whole square, of the distance to the nearest center. The host clips each Voronoi cell to the square with rational arithmetic and checks its vertices. The radius is rounded upward to 24 decimals. A smaller covering radius improves the upper bound. Overlap is allowed.

## 8. Unimodular sequences of length 128

**Question.** How small can the total energy of a sequence's nonzero aperiodic autocorrelations be? [Song, Babu and Palomar](https://arxiv.org/abs/1501.02252) study this integrated sidelobe objective for sequences of unit complex numbers. We fix the length at 128.

**Submission and measurement.** Each nonzero pair $(a,b)$ specifies $z=(a+ib)^2/(a^2+b^2)$. For lag $k$ compute $c_k=\sum_{j=0}^{127-k} z_{j+k}\overline{z_j}$. Minimize $\sum_{k=1}^{127}|c_k|^2$. The host bounds component errors on a decimal grid and rounds the resulting energy upper bound up to 24 places. A phase change may lower some correlations and raise others. The comparison uses the total energy across all 127 lags.

## 9. Erasure-robust frames with 12 directions in four dimensions

**Question.** How well can the worst four surviving directions span four-dimensional space after eight erasures? [Full spark frames](https://arxiv.org/abs/1110.3548) motivate the independence condition. The [P65 instance](https://minmaxarena.com/en/problems/erasure-frames/p65-d4-n12-v1) specifies the stronger quantitative objective. The [published optimality certificates](https://minmaxarena.com/en/proofs/erasure-frames-optimality) cover other sizes.

**Submission and measurement.** Submit 12 nonzero vectors. For each four-element subset $S$, form the matrix $V_S$ with those rows. Maximize the minimum of $\det(V_S)^2/\prod_{i\in S}\|v_i\|^2$ over all 495 subsets. The verifier compares exact rationals. A positive score certifies full spark. Increasing the worst squared volume remains meaningful after independence is achieved.

## 10. Uniform two-factor projections of a four-factor design

**Question.** How evenly can 16 points fill every two-coordinate projection of the four-dimensional unit cube? [Two-dimensional projection uniformity](https://onlinelibrary.wiley.com/doi/10.1002/cjs.11686) motivates the design criterion. The [P62 instance](https://minmaxarena.com/en/problems/worst-projection/p62-d4-n16-v1) uses the worst of the six projections.

**Submission and measurement.** Submit 16 distinct points in $[0,1]^4$. For each coordinate pair, let $F(u,v)$ be the fraction of projected points in $[0,u)\times[0,v)$ with multiplicity. The score is the largest of the six values $\sqrt{\int_{[0,1]^2}(F(u,v)-uv)^2\,du\,dv}$. Minimize this score. The host evaluates the squared discrepancies exactly and rounds the largest square root up to 24 decimals. Changing one coordinate affects three projections. An improvement must reduce the worst error.
