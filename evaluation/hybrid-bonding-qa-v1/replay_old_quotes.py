"""Measure original quote recovery without changing any proposed quote or PDF."""
import re
from collections import Counter

from citation_replay import BASE, OLD, OUT, page_sources, read, save
from kg_pilot.page_quotes import check_spans


def main():
    diagnosis = read(OLD/"26轮逐项归因与核验回放.json")
    cases = {case["id"]:case for case in diagnosis["cases"]}
    counts = Counter()
    rows = []
    for file in sorted((OLD/"citations").glob("*.json")):
        record = read(BASE/"answers/native"/file.name)
        evidence = next(c["messages"][-1]["content"] for c in record["trace"]["calls"] if c["stage"] == "answer")
        pages = page_sources(record, evidence if isinstance(evidence,str) else evidence[0]["text"])
        for link in read(file)["links"]:
            if link.get("quote"):
                counts["accepted_original_quotes"] += 1
                if not check_spans(link["quote"], pages[link["id"]])[0]["matched"]:
                    counts["accepted_quotes_lost"] += 1
        for link in cases.get(file.stem,{}).get("original_rejections",[]):
            quote = link.get("quote")
            matched = bool(quote and check_spans(quote,pages[link["sid"]])[0]["matched"])
            counts["original_rejections"] += 1
            if matched:
                counts["recovered"] += 1
            if matched and re.search(r"[0-9]",quote):
                mutated = re.sub(r"[0-9]", lambda m: str((int(m[0])+1)%10), quote, count=1)
                negative = check_spans(mutated,pages[link["sid"]])[0]["matched"]
                counts["numeric_controls"] += 1
                counts["false_accepts"] += negative
            else:
                negative = None
            rows.append(dict(turn=file.stem, claim=link["n"], source=link["sid"], quote=quote,
                             recovered=matched, changed_number_matched=negative))
    save(OUT/"quote_replay.json",dict(counts=counts,rows=rows))
    print(dict(counts),flush=True)


if __name__ == "__main__":
    main()

