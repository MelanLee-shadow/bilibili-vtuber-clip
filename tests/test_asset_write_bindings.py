"""No profile asset key has a receipt binding surface today (see src/autoslice/asset_write_bindings.py)."""
import pytest

from src.autoslice.asset_write_bindings import asset_binding_surfaces


@pytest.mark.parametrize("asset_key", [
    "persona", "persona_facts", "selection_census_clues", "profile.json", "some_future_asset_key"])
def test_no_asset_key_has_a_binding_surface(asset_key):
    assert asset_binding_surfaces(asset_key) == ()
