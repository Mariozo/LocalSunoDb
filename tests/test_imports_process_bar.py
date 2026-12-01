from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_imports_process_bar_exposes_clear_primary_flow():
    template = (ROOT / "ls_downloader" / "templates" / "downloader.html").read_text(encoding="utf-8")
    assert 'id="imports-process-steps"' in template
    assert 'id="start-import-flow-btn"' in template
    assert 'data-downloader-section-target="connection"' in template
    assert "Savienojums" in template
    assert "Pārbaude un imports" in template
    assert "Rezultāts" in template
