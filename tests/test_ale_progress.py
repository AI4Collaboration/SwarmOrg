"""Check that progressively better legal programs move both ALE scoring curves."""
from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest

from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.progress import ProgressLog, at_tokens, score_progress
from tests._docker import docker_test


PROGRAMS = {
    # Extend a legal walk without ever revisiting a tile.
    "ale-ahc002": """
        int i, j, tile[50][50], di[] = {0,1,0,-1}, dj[] = {1,0,-1,0};
        cin >> i >> j;
        for (auto &row : tile) for (int &id : row) cin >> id;
        bool used[2500] = {};
        for (int step = 0; step < (level == 0 ? 0 : level == 1 ? 4 : 100); ++step) {
            used[tile[i][j]] = true;
            int d = 0;
            for (; d < 4; ++d) {
                int r = i + di[d], c = j + dj[d];
                if (r < 0 || r >= 50 || c < 0 || c >= 50 || used[tile[r][c]]) continue;
                cout << "RDLU"[d];
                i = r; j = c;
                break;
            }
            if (d == 4) break;
        }
        cout << endl;
    """,
    # Replace blank rows with target strings while preserving existing matches.
    "ale-ahc004": """
        int n, m;
        cin >> n >> m;
        for (int i = 0; i < n; ++i) {
            string row;
            if (i < (level == 0 ? 0 : level == 1 ? 1 : n)) cin >> row;
            row.resize(n, '.');
            cout << row << endl;
        }
    """,
    # Each order is a separate round trip. A larger pool can only reduce the distance.
    "ale-ahc006": """
        int a[1000], b[1000], c[1000], d[1000];
        pair<int,int> trips[1000];
        int pool = level == 0 ? 50 : level == 1 ? 200 : 1000;
        for (int i = 0; i < pool; ++i) {
            cin >> a[i] >> b[i] >> c[i] >> d[i];
            int cost = abs(a[i]-400) + abs(b[i]-400) + abs(a[i]-c[i]) + abs(b[i]-d[i])
                     + abs(c[i]-400) + abs(d[i]-400);
            trips[i] = {cost, i};
        }
        sort(trips, trips + pool);
        cout << 50;
        for (int k = 0; k < 50; ++k) cout << ' ' << trips[k].second + 1;
        cout << endl << "151 400 400";
        for (int k = 0; k < 50; ++k) {
            int i = trips[k].second;
            cout << ' ' << a[i] << ' ' << b[i] << ' ' << c[i] << ' ' << d[i] << " 400 400";
        }
        cout << endl;
    """,
    # Arrival is absorbing. Retrying the final step can recover a forgotten move.
    "ale-ahc009": """
        int si, sj, ti, tj;
        double p;
        cin >> si >> sj >> ti >> tj >> p;
        string h[20], v[19], path[400];
        for (auto &row : h) cin >> row;
        for (auto &row : v) cin >> row;
        int start = 20*si + sj, goal = 20*ti + tj;
        queue<int> q;
        q.push(start);
        while (!q.empty()) {
            int u = q.front(), r = u/20, c = u%20;
            q.pop();
            auto visit = [&](int w, char move) {
                if (w == start || !path[w].empty()) return;
                path[w] = path[u] + move;
                q.push(w);
            };
            if (c < 19 && h[r][c] == '0') visit(u+1, 'R');
            if (r < 19 && v[r][c] == '0') visit(u+20, 'D');
            if (c > 0 && h[r][c-1] == '0') visit(u-1, 'L');
            if (r > 0 && v[r-1][c] == '0') visit(u-20, 'U');
        }
        string route = level ? path[goal] : "";
        if (level == 2) route.append(3, route.back());
        cout << route.substr(0, 200) << endl;
    """,
}


def program(task, level):
    return """#include <algorithm>
#include <cstdlib>
#include <iostream>
#include <queue>
#include <string>
#include <utility>
using namespace std;
int main() {
""" + f"    constexpr int level = {level};\n" + PROGRAMS[task] + "}\n"


def ale_progress(task, evaluator):
    stream = BytesIO()
    log = ProgressLog(stream, task, time.monotonic())
    for turn in (1, 2, 3):
        log.response("A", turn, tokens=100)
        log.observe("A", turn, {"candidate": program(task, turn - 1)})
    stream.seek(0)
    return score_progress(stream, evaluator=evaluator)


@docker_test
class AleProgressTests(unittest.TestCase):
    def test_legal_improvements_reach_dev_and_held_out_scores(self):
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        with (tempfile.TemporaryDirectory() as td,
              BenchmarkEvaluator(private, cache_path=Path(td) / "fresh.json") as evaluator):
            for task in PROGRAMS:
                with self.subTest(task=task):
                    progress = ale_progress(task, evaluator)
                    self.assertEqual(progress["counts"], {"evaluated": 3}, progress["candidates"])
                    self.assertEqual(progress["best_so_far"], progress["candidates"])
                    self.assertEqual(progress["best"]["turn"], 3)
                    self.assertEqual(progress["incremental"]["selection_improvements"], 2)
                    self.assertEqual(progress["incremental"]["quality"]["changes"]["better"], 2)
                    self.assertEqual(at_tokens(progress, 99)["status"], "no_result")
                    history = []
                    for turn in (1, 2, 3):
                        checkpoint = at_tokens(progress, turn * 100)
                        self.assertEqual(checkpoint["status"], "scored", checkpoint)
                        best = checkpoint["best"]
                        self.assertEqual(best["turn"], turn)
                        self.assertTrue(best["held_out_valid"])
                        held = best["held_out_details"]
                        self.assertEqual((best["dev_details"]["ac_count"], held["ac_count"]), (20, 100))
                        self.assertEqual(sum(held["case_values"]), held["total_score"])
                        if turn > 1:
                            self.assertEqual(sum(best["increment"]["cases"].values()), 100)
                            self.assertGreater(best["increment"]["cases"]["better"], 0)
                        history.append((best["dev_score"], held["total_score"], best["value"]))
                    for before, after in zip(history, history[1:]):
                        self.assertGreater(after[0], before[0], history)
                        self.assertGreater(after[1], before[1], history)
                        # Higher totals can fall in the same gap between human scores.
                        self.assertGreaterEqual(after[2], before[2], history)
