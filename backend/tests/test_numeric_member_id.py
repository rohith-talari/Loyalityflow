"""Tests for unique numeric (0-9) customer member IDs and owner-side ID verification."""
from app.member_qr import generate_member_code, parse_member_qr_input


def test_generate_member_code_is_unique_numeric_digits():
    codes = {generate_member_code("Trend Salon") for _ in range(200)}
    assert len(codes) == 200
    for code in codes:
        assert len(code) == 8
        assert code.isdigit()
        assert code[0] != "0"
        parsed = parse_member_qr_input(code)
        assert parsed.source == "member_code"
        assert parsed.member_code == code


def test_owner_verifies_customer_by_numeric_id_scoped_to_salon(
    app, make_salon, make_staff, bearer_headers, customer_headers
):
    salon_a, _ = make_salon(name="Alpha Salon")
    salon_b, _ = make_salon(name="Beta Salon")
    make_staff("oa@num.test", role="owner", salon=salon_a)
    make_staff("ob@num.test", role="owner", salon=salon_b)
    ha = bearer_headers("oa@num.test")
    hb = bearer_headers("ob@num.test")

    _, cust_a = customer_headers(salon_a.id, name="Priya", email="priya@num.test")
    _, cust_b = customer_headers(salon_b.id, name="Ravi", email="ravi@num.test")
    id_a = cust_a["member_code"]
    id_b = cust_b["member_code"]

    assert id_a.isdigit() and len(id_a) == 8
    assert id_b.isdigit() and len(id_b) == 8
    assert id_a != id_b

    c = app.test_client()
    ok = c.get(f"/api/salons/{salon_a.id}/customers/verify?code={id_a}", headers=ha)
    assert ok.status_code == 200, ok.get_json()
    body = ok.get_json()
    assert body["verified"] is True
    assert body["customer"]["member_code"] == id_a
    assert body["customer"]["name"] == "Priya"

    # Cross-salon lookup MUST return 404 (strict isolation).
    cross = c.get(f"/api/salons/{salon_b.id}/customers/verify?code={id_a}", headers=hb)
    assert cross.status_code == 404

    # Invalid format returns 400.
    bad = c.get(f"/api/salons/{salon_a.id}/customers/verify?code=abc-xyz", headers=ha)
    assert bad.status_code == 400

    # Directory search by numeric ID also finds the member.
    search = c.get(f"/api/salons/{salon_a.id}/customers?q={id_a}", headers=ha)
    assert search.status_code == 200
    assert [row["member_code"] for row in search.get_json()["items"]] == [id_a]
