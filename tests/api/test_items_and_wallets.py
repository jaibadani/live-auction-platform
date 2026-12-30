def test_item_update_changes_only_what_was_sent(client, seller):
    item = seller.post("/items", {"title": "Lamp", "description": "Brass"}).json()
    seller.patch(f"/items/{item['id']}", {"title": "Old lamp"})
    found = client.get(f"/items/{item['id']}").json()
    assert (found["title"], found["description"]) == ("Old lamp", "Brass")


def test_null_and_blank_titles_are_refused(seller):
    item = seller.post("/items", {"title": "Lamp"}).json()
    for title in (None, "   "):
        assert seller.patch(f"/items/{item['id']}", {"title": title}).status_code == 422


def test_credit_adds_to_the_balance(admin, buyer):
    admin.post(f"/admin/wallets/{buyer.id}/credit", {"amount": 500})
    admin.post(f"/admin/wallets/{buyer.id}/credit", {"amount": 250})
    assert buyer.get("/me").json()["balance"] == 750
    assert admin.post("/admin/wallets/999/credit", {"amount": 1}).status_code == 404
