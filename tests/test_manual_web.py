"""Integrity and endpoint tests for the bilingual user manual (FR/AR)."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

from app.modules.admin import manual_web
from app.modules.assistant import rag

TOC_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "partials" / "_admin_manual_content.html"


def test_manual_toc_matches_backend_chapters_and_is_clean():
    template_html = TOC_TEMPLATE.read_text(encoding="utf-8")
    toc_ids = re.findall(r'data-chapter="([^"]+)"', template_html)

    assert len(toc_ids) == len(set(toc_ids)) == 18
    assert set(toc_ids) == set(manual_web.SPECIFIC_CHAPTER_DATA.keys())

    # No dead simulator JS, typos, old assistant name, or dark-mode-breaking bg-light
    for forbidden in ("startSimProgress", "toggleSimPause", "resetSimProgress", "المخzون", "المnaفع", "سابرينا", "bg-light"):
        assert forbidden not in template_html, f"Forbidden token in manual template: {forbidden}"

    for cid, data in manual_web.SPECIFIC_CHAPTER_DATA.items():
        rendered = manual_web.enrich_chapter_content(cid)
        assert cid in rendered
        assert data["fr_title"] in rendered
        assert data["ar_title"] in rendered
        for forbidden in ("سابرينا", "الاصطnaعي", "المخzون", "المnaفع", "bg-light", "joue un rôle crucial"):
            assert forbidden not in rendered, f"Forbidden token {forbidden!r} in chapter {cid}"

    # Verify chapter 6-4 documents both Ctrl and real Alt shortcuts from _scripts_core.html
    sc_html = manual_web.enrich_chapter_content("6-4")
    for real_key in ("Ctrl + K", "Ctrl + J", "Ctrl + N", "Alt + S", "Alt + B", "Alt + P", "F1", "F2"):
        assert real_key in sc_html, f"Missing real shortcut {real_key!r} in chapter 6-4"


def test_manual_chapter_endpoints_auth_200_and_404(erp_client):
    with patch("app.modules.admin.manual_web.get_current_user", return_value=None):
        assert erp_client.get("/manual/chapter/1-1").status_code == 401

    for cid in manual_web.SPECIFIC_CHAPTER_DATA:
        res = erp_client.get(f"/manual/chapter/{cid}")
        assert res.status_code == 200, cid
        assert "lang-fr" in res.text and "lang-ar" in res.text

    assert erp_client.get("/manual/chapter/99-99").status_code == 404


def test_rag_search_manual_returns_real_chapters():
    sc_hits = rag.search_manual("raccourcis clavier", limit=3)
    assert any(h["chapter_id"] == "6-4" for h in sc_hits)

    scf_hits = rag.search_manual("bilan scf", limit=3)
    assert any(h["chapter_id"] == "6-2" for h in scf_hits)
