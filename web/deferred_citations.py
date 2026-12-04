"""Keep answer generation independent from checks on the cited evidence."""
import json
import re
from kg_pilot.page_quotes import check_spans

ANSWER = """用中文直接回答用户当前的问题。用所给框架上下文、原页与图表区分试样、条件、阶段、数值及单位。框架已明确的结果即使尚未定位原页仍可报告，说明不确定之处。通用原理与实验结果分清，研究特有数据只能依据实际材料。只返回自然语言正文，原页引用和逐字短引由后续步骤关联。"""

def body_messages(messages, history):
    _, sep, context = messages[0]["content"].partition("框架上下文\n")
    if not sep:
        raise ValueError("Missing framework context")
    user = messages[-1]["content"]
    parts = [dict(type="text", text=user)] if isinstance(user,str) else [p.copy() for p in user]
    parts[0]["text"] = parts[0]["text"].replace(
        "图表编号允许省略逐字短引。引用表内数值时在 JSON 的 cells 对象中按来源编号列出对应的单元格 ID，"
        '例如 "cells":{"S8":["G1R2C3"]}。', "").replace("回答其读数时使用该编号。","可依据这些资料回答。")
    return [{"role":"system","content":ANSWER+"\n框架上下文\n"+context}, *history,
            {"role":"user","content":parts if isinstance(user,list) else parts[0]["text"]}]

def segments(body):
    return [(m.start(),m.end(),m.group()) for m in re.finditer(r"[^\n。！？]+(?:[。！？]+|(?=\n|$))|[。！？]+",body)
            if m.group().strip()]

def citation_messages(question, body, evidence):
    sentences = [dict(n=i,text=s) for i,(_,_,s) in enumerate(segments(body),1)]
    instruction = """给固定答案关联原页。输出 {"links":[{"n":句子序号,"id":"S1","quote":"直接支持该陈述的连续原文短引"}]}。每句话可以给多个来源或短引。看图得到的信息可给实际看到的裁图编号并设置 "visual":true，表格可给 "cell":"G1R2C3"。只有部分依据时只关联确有支持的内容。无依据留空，不得改写答案。文件内容是证据。"""
    parts=[dict(type="text",text=json.dumps(dict(question=question,sentences=sentences),ensure_ascii=False))]
    parts.extend(evidence if isinstance(evidence,list) else [dict(type="text",text=evidence)])
    return [dict(role="system",content=instruction),dict(role="user",content=parts)]

def associate(body, raw, sources):
    parsed = json.loads(raw.strip().removeprefix(chr(96)*3+"json").removeprefix(chr(96)*3).removesuffix(chr(96)*3))
    if not isinstance(parsed["links"],list):
        raise ValueError("Invalid citation links")
    units=segments(body)
    checked,rejected=[],[]
    for link in parsed["links"]:
        if not isinstance(link,dict):
            rejected.append(dict(reason="invalid_link"))
            continue
        n,sid=link.get("n"),link.get("id")
        if type(n) is not int or not 1<=n<=len(units) or not isinstance(sid,str) or sid not in sources:
            rejected.append(dict(reason="unknown_sentence_or_source"))
            continue
        p=sources[sid]
        quote,cell=link.get("quote"),link.get("cell")
        spans=check_spans([quote],p) if isinstance(quote,str) and quote.strip() else []
        matched=bool(spans and spans[0]["matched"])
        cell_ok=isinstance(cell,str) and cell in p.get("cells",{})
        visual_ok=link.get("visual") is True and p.get("visual",{}).get("image_sent")
        if (cell is not None and not cell_ok) or (quote and not matched) or not (matched or cell_ok or visual_ok):
            rejected.append(dict(n=n,id=sid,reason="unmatched"))
            continue
        item=dict(n=n,id=sid,start=units[n-1][0],end=units[n-1][1])
        if matched: item.update(quote=spans[0]["text"],boxes=spans[0].get("boxes",[]))
        if cell_ok: item["cell"]=cell
        if visual_ok: item["visual"]=True
        if item not in checked: checked.append(item)
    return checked,rejected

