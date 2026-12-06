"""Opt-in firmware patch for the authenticated fast turn-end experiment."""
import pytest

from tests.test_firmware_recipe import recipe


OPTIONS = dict(
    native_profile=True,
    heltec_spi_hz=8000000,
    rx_header_preserve=True,
    esp32_bulk_spi=True,
    skip_unchanged_erratum_writes=True,
    burst_wake_hint=True,
)


def test_fast_turn_patch_is_exact_and_changes_only_burst_adapter(recipe, tmp_path):
    base, base_id = recipe.prepare_application(tmp_path / "base", **OPTIONS)
    fast, fast_id = recipe.prepare_application(
        tmp_path / "fast", fast_turn_end=True, **OPTIONS)
    assert base_id == "mtb1-9179828658"
    assert fast_id == "mtb1-ec9c9d2178"
    assert {
        name for name in fast if fast[name] != base[name]
    } == {"burst_adapter.hpp"}
    assert recipe.sha(tmp_path / "fast/burst_adapter.hpp") == (
        recipe.FAST_TURN_PATCH["patched_sha256"])
    assert recipe.build_options(
        True, 8000000, fast_turn_end=True)["fast_turn_end"] is True


@pytest.mark.parametrize("value", [1, 0, None, "true"])
def test_fast_turn_option_is_strict_bool(recipe, tmp_path, value):
    with pytest.raises(RuntimeError, match="invalid_fast_turn_end_option"):
        recipe.build_options(True, fast_turn_end=value)
