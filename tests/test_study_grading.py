import base64
import hashlib
import sys
from pathlib import Path

import pymupdf
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import grade_standard_benchmark as grading


def test_original_page_keeps_all_cited_labels_and_exact_final_crop(tmp_path):
    pdf=tmp_path/"paper.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((40,40),"The measured resistance is reported in Fig. 2.")
        doc.save(pdf)
    data=b"recorded image bytes"
    digest=hashlib.sha256(data).hexdigest()
    (tmp_path/digest).write_bytes(data)
    text=dict(type="text",text="[S3] Fig. 2")
    crop=dict(type="image",sha256=digest,mime="image/png")
    row=dict(id="test",result=dict(answer="测量结果[S1, S3]。",sources=[dict(id="S1",doc_id="d",pdf_page=1,
                                     verified_quote="measured resistance")]),trace=dict(pages=[["S3","d",1]],
        visuals=[dict(id="S3",image_sent=True,doc_id="d",page=1),dict(id="S4",image_sent=False)],
        calls=[dict(stage="answer",messages=[dict(role="user",content=[text,crop])])]))
    page,=grading.originals(row,{"d":{"sha256":grading.sha(pdf)}},{"d":{"local_path":str(pdf),"title":"Study"}})
    assert page["aliases"]=={"S1":"measured resistance","S3":None}
    entries=[{"answers":[{"id":"anonymous","answer_crops":grading.answer_crops(row)}]}]
    content=grading.grading_content(entries,tmp_path)
    assert "anonymous" in content[1]["text"] and "[S3]" in content[1]["text"]
    assert base64.b64decode(content[2]["image_url"]["url"].split(",")[1])==data
    (tmp_path/digest).write_bytes(b"wrong image")
    with pytest.raises(ValueError,match="裁图指纹"):
        grading.grading_content(entries,tmp_path)
