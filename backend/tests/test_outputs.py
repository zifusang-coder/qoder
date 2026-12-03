from app.services.outputs import public_output_data


def test_public_output_data_relativizes_nested_cards(tmp_path):
    root = tmp_path / "outputs"
    card = root / "adhoc" / "t1" / "abc" / "card-01.png"
    card.parent.mkdir(parents=True)
    card.write_bytes(b"png")
    data = {"path": str(card), "cards": [{"index": 1, "path": str(card)}]}
    payload = public_output_data(data, root)
    assert payload["path"] == "adhoc/t1/abc/card-01.png"
    assert payload["cards"][0]["path"] == "adhoc/t1/abc/card-01.png"