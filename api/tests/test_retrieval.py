from app.retrieval.documents import split_identifier, tokenize
from app.retrieval.hybrid import ScoredTable, adaptive_cutoff, rrf


def test_split_identifier():
    assert split_identifier("orderDate") == ["order", "date"]
    assert split_identifier("order_items") == ["order", "items"]


def test_tokenize_stems_plurals():
    assert tokenize("returns categories boxes") == ["return", "category", "box"]


def test_rrf_rewards_agreement():
    s = rrf([["a", "b", "c"], ["b", "a", "d"]])
    assert s["a"] == s["b"]  # ranks 1+2 and 2+1
    assert s["a"] > s["c"] and s["a"] > s["d"]


def test_adaptive_cutoff_bounds():
    ranked = [ScoredTable(t, s) for t, s in [("a", 1.0), ("b", 0.9), ("c", 0.2), ("d", 0.6), ("e", 0.1)]]
    kept = [x.table for x in adaptive_cutoff(ranked, min_k=2, max_k=8, rel_threshold=0.5)]
    assert kept == ["a", "b", "d"]
    assert len(adaptive_cutoff(ranked, min_k=2, max_k=2, rel_threshold=0.0)) == 2
    assert [x.table for x in adaptive_cutoff(ranked, min_k=4, max_k=8, rel_threshold=0.95)] == ["a", "b", "c", "d"]


def test_retriever_finds_the_right_tables(idx):
    def top(q, mode="hybrid", k=3):
        return [x.table for x in idx.retriever.rank(q, mode)[:k]]

    assert "returns" in top("Which products had the most returns?")
    assert "payments" in top("How much was paid by paypal?")
    assert "reviews" in top("average rating per product", k=2)
    assert "warehouses" in top("stock levels in each warehouse")
    assert "marketing_campaigns" in top("budget of the black friday campaign", "bm25")


def test_value_boost_pulls_in_tables(idx):
    q = "How many customers are from Brazil?"
    boost = idx.linker.tables_for(q)
    assert "customers" in boost
    kept = [x.table for x in idx.retriever.retrieve(q, boost=boost)]
    assert "customers" in kept


def test_mode_none_returns_everything(idx):
    assert len(idx.retriever.retrieve("anything", mode="none")) == len(idx.schema.tables)
