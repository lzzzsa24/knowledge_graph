"""Choose the depth of post-answer evidence checks and keep page references portable."""
import json
import re

from kg_pilot.qa import QAError
from web import anchored_citations


FORMAT = """
返回 JSON 对象，例如 {"answer":"正文[S1]。","title":"短标题","question_type":"general","key_points":[]}。
answer 字段为含实际 [S编号] 的完整中文回答，title 为简短会话标题。
question_type 按用户实际请求填 general、value、conditions 或 cross_study。原理、定义、现状和工艺概览属于 general；
只有需要给具体测量值、具体工艺参数或比较不同研究的实证结论才用后三类。普通解释中自发举数字例子不会改变问题类型。
若问题要求多个试样、研究或条件，逐项回答；找不到的一方在 answer 中明确指出具体缺口。
key_points 逐项复制 answer 中回答用户所问数值、条件或比较各方的核心短句（省略来源编号）；泛泛的背景和建议不列入。
"""
VALUE = re.compile(r"多少(?!种|类|个(?:阶段|类别|步骤))|百分之|百分点|分别为几|几(?:度|小时|分钟|纳米|微米)|(?:实测|测量|试验|测试|实验)(?:的)?(?:数值|结果)(?:如何|怎样|是|为)|具体(?:数值|读数|结果)|\bhow (?:much|many(?!\s+(?:types|kinds|stages|steps))|long|hot)\b|\b(?:measured value|numerical value|at what|what was the (?:measured|peak))\b",re.I)
CONDITIONS = re.compile(r"(?:工艺|实验|退火|键合|活化|沉积|抛光|测试)(?:的)?(?:条件|参数|温度|压力|时长|气氛|配方)(?:是|为|如何设|分别|[？?]|$)|(?:什么|何种|怎样的)(?:气氛|温度|压力|工艺条件)|\b(?:anneal(?:ing)? (?:duration|ambient)|process parameters|under what conditions?)\b",re.I)
QUANTITY = re.compile(r"(?:\d+(?:\.\d+)?\s*(?:°\s*C|℃|MPa|mΩ|µm|μm|nm|J/m²|纳米|微米|摄氏度|分钟|小时|%))",re.I)
EXPLICIT_CROSS = re.compile(r"跨(?:论文|文献|研究)|不同(?:论文|文献|研究).{0,16}(?:对比|比较|异同)|两篇.{0,16}(?:比较|对比|分别)|\bacross (?:papers|studies)\b",re.I)


def unpack(raw, question, resolved, compared):
    try:
        data = json.loads(re.sub(r"^"+chr(96)*3+r"(?:json)?\s*|\s*"+chr(96)*3+r"$","",raw.strip(),flags=re.I))
    except ValueError:
        if raw.lstrip().startswith(("{",chr(96)*3+"json")):
            raise QAError("模型返回的问答结构不完整，请重试。") from None
        data = None
    if isinstance(data,dict) and not isinstance(data.get("answer"),str):
        raise QAError("模型未返回可显示的答案正文。")
    data = data if isinstance(data,dict) else {}
    kind = data.get("question_type")
    if kind not in ("general","value","conditions","cross_study"):
        kind = "general"
    # The explicit request wins even when a provider ignores the structured format.
    if compared or EXPLICIT_CROSS.search(question):
        kind = "cross_study"
    elif kind=="general" and VALUE.search(question):
        kind = "value"
    elif kind=="general" and CONDITIONS.search(question):
        kind = "conditions"
    elif not data and QUANTITY.search(question+" "+resolved):
        kind = "value"
    focus = data.get("key_points",[])
    return data.get("answer",raw), kind, [p for p in focus if isinstance(p,str) and p.strip()] if isinstance(focus,list) else [], data.get("title")


def core_claims(body, claims, focus):
    def clean(s):
        return re.sub(r"[\s*，,。；;：:！？!?]","", anchored_citations.MARKER.sub("",s))
    texts = [clean(p) for p in focus]
    pairs = [(c,clean(body[c["start"]:c["end"]])) for c in claims]
    if not texts:
        return claims
    selected = set()
    for point in texts:
        matched = {c["n"] for c,phrase in pairs if min(len(point),len(phrase))>=3
                   and (point in phrase or phrase in point)}
        if not matched:
            return claims
        selected.update(matched)
    return [c for c in claims if c["n"] in selected]



def locator(p):
    ref = {k:p[k] for k in ("id","doc_id","pdf_page","pdf_sha256","title","image_kind") if k in p}
    if p.get("visual"):
        ref["visual"] = {k:p["visual"][k] for k in ("kind","label","digest") if k in p["visual"]}
    return ref


def page_answer(body, claims, by_id):
    text = body
    for c in reversed(claims):
        offset=c["end"]
        text=text[:offset]+"".join("["+s+"]" for s in c["hints"])+text[offset:]
    used={s for c in claims for s in c["hints"]}
    return dict(answer=text,original_answer=body,answerability="unassessed",citation_issues=[],
                sources=[dict(locator(p),page_reference=True) for sid,p in by_id.items() if sid in used])

