# Research questions and measures of progress

The [ten tasks](../config.json) are open-ended construction problems. A researcher chooses the method and can improve a valid result throughout the run. A finite submission yields a certified bound. Solving the corresponding optimization problem would also require a matching bound in the opposite direction.

The sources below distinguish a mathematical problem from our representation and choice of parameters. A paper on a problem family does not establish that its authors studied our exact instance. A better run can improve on its own previous best while remaining below the published frontier.

## Common measurement

Let $q(x)$ be the [host score](../swarmorg/research_scoring.py) of a verified construction. Set $s=1$ for maximization and $s=-1$ for minimization. At budget $b$, $B_N(b)$ is the best verified score in one run at size $N$ up to that point, in the original units.

- **Progress within one run** is $s[B_N(b)-B_N(b_0)]$. Use the first valid score or a specified earlier checkpoint as the reference. Track the time of first success and each strict improvement. The first valid score starts the curve. A further submission counts as a record only if its verified score improves.
- **Uplift over a baseline** is $s[B_N(b)-B_R(b)]$ for the same problem, model, seed and settings. The [formal report](../swarmorg/research_report.py) uses the single-agent baseline $R=1$. Name both sizes for other comparisons. For a relative change, divide the signed difference by the absolute reference score and multiply by 100. If the reference is zero, report the absolute difference only. A missing result is a separate outcome.
- **Budget matching** uses separate prefixes for elapsed time, cumulative reported tokens and total responses. Use the smaller observed budget of the pair on the chosen axis and compare the last verified best at or before that cutoff. Token counts include input, cached input counted once, and output. Report each full run separately. Equal per-member turns give larger teams more aggregate work. Do not add raw gains across tasks.
- **Remaining room** is tested by verifying a construction better than the single calibration run’s best result. An outside construction is never a swarm observation or an estimate of expected uplift. The [current selection](research.md#how-we-chose-the-problems) uses the same within-run checkpoints for every candidate. Cross-size results play no role in eligibility or ordering.

The formulas below describe the score before any stated conservative rounding. Increasing a lower bound or decreasing an upper bound counts as progress. For example, reducing a covering radius from 0.125 to 0.120 gives a gain of 0.005, or 4%. This is progress if the scores are successive records in one run and uplift if they are the baseline and team scores at a common budget. Every comparison uses the submitted representation and the same [verifier](../swarmorg/continuous.py).

## 1. Three-dimensional Navier–Stokes

**Question.** At prescribed enstrophy, how large can the instantaneous enstrophy growth rate of an unforced incompressible flow be? [Ayala and Protas](https://arxiv.org/abs/1605.05742) study this variational problem and discuss global versus local maximizers. Here the domain is the periodic cube of side $2\pi$ with normalized volume, viscosity $0.01$ and initial enstrophy $1/2$. A result describes an initial field. It cannot resolve global regularity.

**Submission and measurement.** Choose the frequencies and complex coefficients of a mean-zero, divergence-free Fourier field. The host adds conjugate modes. Let $A$ be the sum of squared coefficient norms weighted by $|k|^2$, $B$ the corresponding sum with weights $|k|^4$, and $T$ the cubic stretching term summed over all interacting triads. After normalization and choosing the better sign of the field, maximize $|T|/A^{3/2}-B/(100A)$. The first term is rounded down to 24 decimals. A higher certified rate can come from a different mode set or improved coefficients on the same modes.

## 2. Sidon autoconvolution

**Question.** How low can the highest peak of $f*f$ be for a nonnegative function of integral one supported on $[-1/4,1/4]$? [Matolcsi and Vinuesa](https://arxiv.org/abs/0907.1379) study the extremal problem. The [C1a table](https://teorth.github.io/optimizationproblems/constants/1a.html) separates upper and lower bounds. A density bounds the optimum from above.

**Submission and measurement.** Submit nonnegative weights on $m$ equal bins. Normalize them to masses $h_i$. Minimize $2m\max_k\sum_{i+j=k} h_i h_j$. The full linear convolution checks every peak because the function is linear between successive knots. Changing the grid or redistributing mass can lower the bound.

## 3. Barnard–Steinerberger autocorrelation

**Question.** How high can the weakest overlap of a unit-mass density with its translates be over all shifts from zero to one? [Barnard and Steinerberger](https://arxiv.org/abs/1903.08731) study this sharp inequality. The [C1c table](https://teorth.github.io/optimizationproblems/constants/1c.html) tracks both bounds.

**Submission and measurement.** Submit masses $h_i$ on bins of width $1/q$ after normalization. Maximize $q\min_{0\le j\le q}\sum_i h_i h_{i+j}$ with zero extension. Checking all integer lags covers the interval by linearity between knots. Raising the minimum improves the lower bound, even when a different shift becomes limiting. The classical upper bound of about 0.4107675 in the C1c table leaves a narrow range near the frontier. Keep the full comparison precision.

## 4. Erdős minimum overlap

**Question.** How small can the worst overlap between two complementary densities be when one is translated by an arbitrary distance? This is the continuous version of an additive combinatorics problem about difference multiplicities. [Haugland](https://arxiv.org/abs/1609.08000) gives a 51-step example. The [C1b table](https://teorth.github.io/optimizationproblems/constants/1b.html) records bounds including the rounding correction for that example.

**Submission and measurement.** Choose $m$ equal intervals on $[-1,1]$. The verifier scales the submitted heights so that $\sum h_i=m/2$ and checks $0\le h_i\le 1$. The second function has heights $1-h_i$ on the same support. Extend both by zero. Minimize $(2/m)\max_s \sum_i h_i(1-h_{i+s})$, summing only over valid index pairs. Testing every integer lag covers all extrema by linear interpolation. Finer grids and new height profiles can lower the upper bound.

## 5. Signed autoconvolution

**Question.** How low can the largest absolute value of an autoconvolution be when the function may change sign? See [Georgiev et al., Problem 6.4](https://arxiv.org/abs/2511.02864) and the [C1d table](https://teorth.github.io/optimizationproblems/constants/1d.html). Negative lobes allow cancellation and can create a new limiting negative peak.

**Submission and measurement.** Submit signed weights with nonzero sum on $m$ equal bins on $[-1/4,1/4]$. Normalize to masses $h_i$ with sum one. Minimize $2m\max_k |\sum_{i+j=k}h_i h_j|$. The host computes the full signed convolution exactly before taking the absolute peak. Lowering the worst excursion improves the upper bound.

## 6. Heilbronn triangles in a square

**Question.** How large can the least triangle area be among 20 points in the unit square? [Monji, Modir and Kocuk](https://arxiv.org/abs/2512.14505) study global optimization for this family. The [H(20) record](https://leapsinbounds.org/constants/heilbronn-square-20/) gives distinct lower and upper bounds for this size.

**Submission and measurement.** Submit 20 distinct points. Maximize the minimum of $|\det(p_j-p_i,p_k-p_i)|/2$ over all 1,140 triples. The host uses exact determinants. A single collinear triple makes the score zero. Raising the smallest area improves the lower bound.

## 7. Star discrepancy of 100 points

**Question.** Which 100 points in the unit square approximate uniform area most accurately on every rectangle anchored at the origin? [Clément et al.](https://arxiv.org/abs/2407.11533) report constructions at this size using permutation selection and coordinate optimization.

**Submission and measurement.** Minimize the supremum of the absolute difference between the fraction of points in $[0,u)\times[0,v)$ and $uv$. The host evaluates both sides of every jump on the coordinate grid, including the outer boundary. Reducing the worst counting error tightens the upper bound on minimum star discrepancy.

## 8. Spherical code of 80 points in five dimensions

**Question.** For 80 unit vectors in five dimensions, how large can the minimum angular separation be? [Cohn's data set](https://dspace.mit.edu/handle/1721.1/153543) and the [code table](https://spherical-codes.org/) document this instance. The table marks proven optima with an asterisk. Its five-dimensional 80-point entry is unstarred.

**Submission and measurement.** Normalize 80 nonzero vectors and maximize $2-2\max_{i<j}\langle u_i,u_j\rangle$ over 3,160 pairs. The maximum inner product is rounded upward to 24 decimals. This certifies a lower bound on the minimum squared chord. Report relative gains in squared chord length.

## 9. Komlós discrepancy constant

**Question.** How large a discrepancy can a matrix force even under the best choice of column signs? [Kunisky](https://arxiv.org/abs/2111.02974) gives explicit constructions. The [C24a bounds](https://teorth.github.io/optimizationproblems/constants/24a.html) concern the sharp universal constant. Our finite search supplies lower bounds on that constant.

**Submission and measurement.** Submit a nonzero real square matrix $A$ of size $2\le n\le18$. Maximize $\min_{\epsilon\in\{-1,1\}^n}\|A\epsilon\|_\infty/\max_j\|A_{:j}\|_2$. The verifier uses the largest column norm as a common scaling factor, exhausts $2^{n-1}$ sign choices by global sign symmetry and rounds the result down to 24 decimal places. A team can change the dimension, support or entries of the matrix.

## 10. Centered Hardy–Littlewood maximal constant

**Question.** What is the sharp weak $(1,1)$ constant of the centered maximal operator over axis-parallel squares in the plane? See [Tomar's preprint](https://hexagonmath.org/pdf/2611.00479v1) and the [C47a bounds](https://teorth.github.io/optimizationproblems/constants/47a.html). The choice of squares and centering matters.

**Submission and measurement.** Submit up to 128 positive point masses and up to 4,096 subsets. The host includes singletons. For a subset of mass $S$, intersect squares of half-side $\sqrt S/2$ around its atoms, rounding the half-side down. Each point of the intersection is a center attaining average at least one. Maximize the exact union area of these rectangles divided by total mass. This is a certified lower bound. Changing the atoms or certifying more of the level set can raise it. A certificate improvement alone need not imply a better underlying measure.
