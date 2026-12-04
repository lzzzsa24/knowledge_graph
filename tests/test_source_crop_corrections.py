import asyncio
import base64
import hashlib
from io import BytesIO

import pymupdf
import pytest
from PIL import Image

from kg_pilot import source_crop_corrections as corrections
from kg_pilot.native_library import file_hash, save


@pytest.fixture
def checkpoint(tmp_path, monkeypatch):
    pdf_path = tmp_path / "paper.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page(width=400, height=400).draw_rect((30, 40, 200, 200))
        caption = pdf.new_page(width=400, height=400)
        caption.insert_text((20, 35), "Fig. 3. Specimen profiles.")
        caption.insert_text((220, 35), "Panel (b) shows the result.")
        pdf.new_page()
        pdf.save(pdf_path)
    crop = tmp_path / "crop.png"
    crop.write_bytes(b"original crop")
    revision = file_hash(pdf_path)
    item = {"type":"image", "page_idx":0, "img_path":crop.name, "image_sha256":file_hash(crop),
            "source_bbox":[30, 40, 200, 200]}
    findings = [{"page":2, "kind":"missing"}, {"page":3, "kind":"clipped"}]
    audit = {"revision":revision, "status":"needs_review", "items":[item], "held":findings}
    plan = {"action":"bind_caption", "page":1, "kind":"image", "sha256":item["image_sha256"],
            "caption_page":2, "caption_boxes":[[40, 55, 480, 110], [540, 55, 980, 110]],
            "label":["image", "3"]}
    registry = tmp_path / "corrections.json"
    save(registry, {revision:[plan]})
    monkeypatch.setattr(corrections, "REGISTRY", registry)
    return pdf_path, crop, audit


def test_cross_page_caption_preserves_inventory_and_unrelated_hold(checkpoint, monkeypatch):
    pdf, crop, audit = checkpoint
    calls = []

    async def review(doc, page, items, hooks, *, repair_evidence, related_pages):
        calls.append((page, list(related_pages)))
        return {"issues":[], "confirmed":True}

    monkeypatch.setattr(corrections, "review_page", review)
    correction = corrections.pending_source_correction(audit)
    result = asyncio.run(corrections.apply_source_correction(pdf, crop.parent, audit, None, correction))
    assert calls == [(1, [2]), (2, [1])]
    assert result["status"] == "needs_review" and result["held"] == audit["held"][1:]
    item = result["items"][0]
    assert item["page_idx"] == 0 and item["caption_page_idx"] == 1
    assert item["image_caption"] == ["Fig. 3. Specimen profiles. Panel (b) shows the result."]
    assert item["image_sha256"] == file_hash(crop) and "image_caption" not in audit["items"][0]
    assert not corrections.pending_source_correction(result)


@pytest.mark.parametrize("changed_crop", [False, True])
def test_refused_or_stale_correction_preserves_existing_findings(checkpoint, monkeypatch, changed_crop):
    pdf, crop, audit = checkpoint
    calls = []

    async def review(*args, **kwargs):
        calls.append(args[1])
        return {"issues":[], "confirmed":args[1] == 1}

    if changed_crop:
        crop.write_bytes(b"different crop")
    monkeypatch.setattr(corrections, "review_page", review)
    correction = corrections.pending_source_correction(audit)
    result = asyncio.run(corrections.apply_source_correction(pdf, crop.parent, audit, None, correction))
    assert calls == ([] if changed_crop else [1, 2])
    assert result["status"] == "needs_review" and result["held"] == audit["held"]
    assert result["items"] == audit["items"]
    assert not result["source_correction_attempts"][correction[0]]["confirmed"]
    assert not corrections.pending_source_correction(result)


def test_source_checks_overlap_two_pages_and_drain_on_failure(checkpoint, monkeypatch):
    pdf, crop, audit = checkpoint
    digest, operations = corrections.pending_source_correction(audit)
    operations = [*operations, {"action":"confirm_existing", "page":3, "retained_sha256":[]}]
    completed = []
    active = peak = 0

    async def review(source, page, *args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0)
            assert len(source) == 3
            completed.append(page)
            if page == 1:
                raise RuntimeError("model check failed")
            return {"issues":[], "confirmed":True}
        finally:
            active -= 1

    monkeypatch.setattr(corrections, "review_page", review)
    with pytest.raises(RuntimeError, match="model check failed"):
        asyncio.run(corrections.apply_source_correction(pdf, crop.parent, audit, None, (digest, operations)))
    assert peak == 2 and sorted(completed) == [1, 2, 3]
    assert audit["status"] == "needs_review" and "source_correction_attempts" not in audit


def test_recover_exact_embedded_image_hidden_by_slide_overlay(tmp_path):
    stream = BytesIO()
    Image.new("RGB", (24, 24), "red").save(stream, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=400, height=400)
        placement = pymupdf.Rect(40, 40, 100, 100)
        xref = page.insert_image(placement, stream=stream.getvalue())
        page.draw_rect(placement, color=(0, 0, 1), fill=(0, 0, 1))
        digest = hashlib.sha256(corrections.embedded_image_png(pdf, xref)).hexdigest()
        correction = {"action":"add_embedded_image", "page":1, "xref":xref,
                      "embedded_pdf_bbox":list(placement), "embedded_sha256":digest,
                      "retained_sha256":[]}
        items = []
        corrections._apply(pdf, tmp_path, items, correction)
        assert page.get_pixmap(clip=placement).pixel(25, 25) == (0, 0, 255)
        assert items[0]["image_sha256"] == digest
        with Image.open(items[0]["img_path"]) as restored:
            assert restored.getpixel((12, 12)) == (255, 0, 0)
        with pytest.raises(ValueError, match="内容与复核版本不匹配"):
            corrections._apply(pdf, tmp_path, [], {**correction, "embedded_sha256":"stale"})


def test_recover_inline_image_with_source_position_within_page(tmp_path):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=100, height=100)
        page.insert_text((10, 10), "placeholder")
        pdf.update_stream(page.get_contents()[0], b"q\n20 0 0 20 -5 10 cm\n"
                          b"BI /W 1 /H 1 /BPC 8 /CS /RGB /F /AHx ID\nff0000>\nEI\nQ\n")
        bbox = [-5, 70, 15, 90]
        png = corrections.inline_image_png(page, bbox)
        digest = hashlib.sha256(png).hexdigest()
        items = []
        corrections._apply(pdf, tmp_path, items, {"action":"add_embedded_image", "page":1, "xref":0,
                           "embedded_pdf_bbox":bbox, "embedded_sha256":digest, "retained_sha256":[]})
        assert items[0]["source_bbox"] == [0, 70, 15, 90]
        assert items[0]["image_sha256"] == file_hash(tmp_path / items[0]["img_path"]) == digest
        with Image.open(items[0]["img_path"]) as restored:
            assert restored.getpixel((0, 0)) == (255, 0, 0)


def test_transparent_source_review_preview_shows_black_labels(tmp_path):
    path = tmp_path / "source.png"
    stored = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
    stored.putpixel((1, 0), (0, 0, 0, 255))
    stored.save(path)
    digest = file_hash(path)

    class Hooks:
        async def invoke(self, messages):
            url = messages[0]["content"][-1]["image_url"]["url"]
            with Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1]))) as preview:
                assert preview.getpixel((0, 0)) == (255, 255, 255)
                assert preview.getpixel((1, 0)) == (0, 0, 0)
            return '{"issues":[], "confirmed":true}'

    with pymupdf.open() as pdf:
        pdf.new_page()
        item = {"type":"image", "page_idx":0, "image_sha256":digest, "img_path":str(path),
                "source_bbox":[10, 10, 12, 11], "preview_source":"verified_pdf_image_object"}
        asyncio.run(corrections.review_page(pdf, 1, [item], Hooks(), repair_evidence={}))
    assert file_hash(path) == digest
