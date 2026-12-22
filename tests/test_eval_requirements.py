from scripts.eval_requirements import closest, score


def test_closest_finds_a_reworded_line_and_refuses_a_different_one():
    reqs = [{"text": "Experience with SQL databases like MySQL or PostgreSQL"},
            {"text": "Fluent English"}]
    hit, _ = closest("Experience with SQL databases like MySQL and PostgreSQL", reqs)
    assert hit is reqs[0]
    miss, _ = closest("Kubernetes in production", reqs)
    assert miss is None


def test_score_leaves_out_na_and_says_which_way_misses_lean():
    rows = [{"truth": "met", "model": "met"},
            {"truth": "met", "model": "partial"},
            {"truth": "unmet", "model": "partial"},
            {"truth": "partial", "model": None},
            {"truth": "n/a", "model": "unmet"}]
    assert score(rows) == {"counted": 4, "matched": 3, "agree": 1, "too_strict": 1, "too_generous": 1}
