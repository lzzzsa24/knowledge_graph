"""Resume the answer-first trial with a single subscribed call at a time."""
import argparse
from collections import Counter
from pathlib import Path
import time

from answer_first import HERE, OUT, TIMING_IDS, answer_question, inputs, paired, read, save
from review_answer_first import LANES, judge_batch, rubric
from report_answer_first import main as report

def run_step(stage, ids, action):
    for attempt, delay in enumerate((0,60,180),1):
        if delay:
            print("cooldown",delay,"seconds before",stage,ids,flush=True)
            time.sleep(delay)
        try:
            action()
            return
        except (OSError, RuntimeError, ValueError, KeyError, AssertionError) as exc:
            message=str(exc)[:480]
            save(OUT/"failures"/f"{int(time.time())}-{stage}.json",dict(stage=stage,ids=ids,attempt=attempt,error=message))
            print("retryable failure",stage,ids,message,flush=True)
            if attempt==3:
                raise

def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("--after",choices=["answers","citations","core","support","timing"],default="answers")
    args=cli.parse_args()
    # A single pre-existing diagnostic retry may still own its one question.
    import psutil
    diagnostic = []
    for process in psutil.process_iter(["cmdline"]):
        argv = process.info.get("cmdline") or []
        if any(str(arg).replace(chr(92), "/").endswith("tmp/observe_deferred_retry.py") for arg in argv):
            try:
                if Path(process.cwd()).resolve() == HERE.parents[1]:
                    diagnostic.append(process)
            except (OSError, psutil.Error):
                continue
    if diagnostic:
        print("waiting for current diagnostic call",flush=True)
        psutil.wait_procs(diagnostic, timeout=1250)
        if any(p.is_running() for p in diagnostic):
            raise RuntimeError("Diagnostic call still running")
    qs,_,_=inputs()
    stages=["answers","citations","core","support","timing"]
    with paired.process_lock(OUT):
        for stage in stages[stages.index(args.after):]:
            if stage in ("core","support"):
                rev=rubric.Review()
                for i in (1,2,3):
                    pending=[]
                    for q in qs:
                        files=[OUT/"grades"/stage/f"{q['id']}.{n}.json" for n in (1,2,3)]
                        if files[i-1].exists():continue
                        if i==3:
                            a,b=(read(f)["votes"] for f in files[:2])
                            if all([t["verdict"] for t in a[l]]==[t["verdict"] for t in b[l]] for l in LANES):continue
                        pending.append(q)
                    bs=4 if stage=="core" else 2
                    for j in range(0,len(pending),bs):
                        batch=pending[j:j+bs]
                        run_step(stage,[q["id"] for q in batch],lambda:judge_batch(batch,rev,stage,i))
            else:
                for q in qs:
                    if stage=="timing" and q["id"] not in TIMING_IDS:continue
                    directory=OUT/{"timing":"timing","answers":"answers","citations":"citations"}[stage]
                    if all((directory/f"{q['id']}.{n}.json").exists() for n in range(1,len(q["turns"])+1)):continue
                    run_step(stage,[q["id"]],lambda:answer_question(q,stage))
            print("completed stage",stage,flush=True)
        report()
if __name__=="__main__":main()

