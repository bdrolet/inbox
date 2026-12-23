from repo.vectors import to_text
from tests.conftest import unit_vec


def test_to_text():
    assert to_text([0.5, 1.0]) == "[0.5,1.0]"


def test_both_drivers_return_dict_rows(db):
    assert db.execute("SELECT 1 AS one").fetchone() == {"one": 1}


def test_vector_distance_from_text_params(db):
    row = db.execute(
        "SELECT %s::vector <=> %s::vector AS d", (to_text(unit_vec(0)), to_text(unit_vec(1)))
    ).fetchone()
    assert abs(row["d"] - 1.0) < 1e-6


def test_empty_array_param(db):
    assert db.execute("SELECT cardinality(%s::text[]) AS n", ([],)).fetchone() == {"n": 0}
