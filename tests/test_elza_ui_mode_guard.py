from io import BytesIO

from LS_Elza import ui
from ls_web.elza_controller import read_ls_elza_request_body


def test_stale_track_mode_is_cleared_when_no_track_is_selected():
    rendered = ui.render_ls_elza_script_state_bootstrap_assets()

    assert 'selectedMode === "TRACK_DB"' in rendered
    assert "hasSingleSelectedTrack" in rendered
    assert 'selectedMode = ""' in rendered
    assert "localStorage.removeItem(selectedModeStorageKey)" in rendered


def test_elza_request_body_accepts_chunked_http_payloads():
    class Request:
        headers = {"Transfer-Encoding": "chunked"}
        rfile = BytesIO(b"5\r\nhello\r\n0\r\n\r\n")

    assert read_ls_elza_request_body(Request(), 100) == b"hello"
