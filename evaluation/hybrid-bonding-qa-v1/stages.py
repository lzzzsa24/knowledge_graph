"""Finish the running paired pilot and then execute the agreed larger stages."""

from collections import Counter
import subprocess
import sys
import time

from review import HERE, Review, answer_process_running, read, write


LANES = ("demo", "native")
STAGES = ("pilot", "natural", "full")


def progress(review, stage, questions):
    counts = {lane: Counter() for lane in LANES}
    paired = Counter()
    groups = {}
    for question in questions:
        qid = question["id"]
        rounds = len(question["turns"])
        grade_path = review.output / "grades" / f"{qid}.json"
        grade = read(grade_path)["consensus"] if grade_path.exists() else None
        group = groups.setdefault(question["section"], {"questions": 0, **{lane: Counter() for lane in LANES}})
        group["questions"] += 1
        for lane in LANES:
            lane_counts = counts[lane]
            lane_counts["planned_turns"] += rounds
            for n in range(1, rounds + 1):
                path = review.output / "answers" / lane / f"{qid}.{n}.json"
                if path.exists():
                    lane_counts[read(path)["status"] + "_turns"] += 1
            if grade:
                values = grade[lane]
                scores = values["scores"]
                assessed = all(s is not None for s in scores)
                group[lane]["assessed"] += assessed
                group[lane]["complete"] += assessed and min(scores) == 2
                lane_counts["cited_original_pages"] += sum(values["page_citations"])
                lane_counts["unlocated_citations"] += sum(values["unlocated_citations"])
                lane_counts["turns_with_full_citation_support"] += values["citations"].count("all")
                evidence = values["coverage"]
                if evidence:
                    lane_counts["cross_study_claims"] += len(evidence)
                    lane_counts["cross_study_claims_supported"] += evidence.count(True)
                    lane_counts["cross_study_claims_unresolved"] += evidence.count(None)
                    minimum = review.rules[qid]["evidence_targets"]["minimum_independent_studies"]
                    lane_counts["cross_study_questions_complete"] += all(evidence) and min(values["independent_counts"]) >= minimum
        if grade:
            paired["reviewed_questions"] += 1
            left, right = (grade[lane]["scores"] for lane in LANES)
            if None in left or None in right:
                paired["undecided_questions"] += 1
            else:
                a, b = min(left) == 2, min(right) == 2
                paired[{(True, True): "both_complete", (True, False): "demo_only_complete",
                        (False, True): "native_only_complete", (False, False): "neither_complete"}[a, b]] += 1
    data = {"edition": review.bank["edition"], "stage": stage, "questions": len(questions),
            "lanes": counts, "paired": paired, "groups": groups}
    write(review.output / "progress.json", data)
    return data


def launch(review, stem, *args):
    command = [sys.executable, "-B", "-u", "-X", "utf8", str(HERE / (stem + ".py")), *args]
    log = review.output / "logs" / (stem + "-" + args[1] + ".log")
    log.parent.mkdir(exist_ok=True)
    with log.open("ab") as stream:
        return subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)


def run_stage(review, stage, questions, already_running):
    answer = None if already_running else launch(review, "run", "--stage", stage)
    if answer:
        while not answer_process_running(review.output) and answer.poll() is None:
            time.sleep(2)
    judge = launch(review, "review", "--stage", stage, "--follow")
    while True:
        data = progress(review, stage, questions)
        active = answer_process_running(review.output) or (answer is not None and answer.poll() is None)
        if not active and judge.poll() is not None:
            break
        time.sleep(20)
    if judge.returncode:
        judge = launch(review, "review", "--stage", stage)
        judge.wait()
        data = progress(review, stage, questions)
    return data, judge.returncode


def main():
    review = Review()
    calibration = read(review.output / "grading_calibration.json")
    if any(row["actual"] != row["expected"] for row in calibration.values()):
        raise RuntimeError("The frozen scoring examples have not passed")

    for stage in STAGES:
        questions = [q for q in review.bank["questions"] if (
            q["id"] in review.lock["pilot_ids"] if stage == "pilot" else
            stage == "full" or not q["paper_titles_provided"])]
        print(f"Stage {stage}: {len(questions)} questions", flush=True)
        already_running = stage == "pilot" and answer_process_running(review.output)
        data, review_status = run_stage(review, stage, questions, already_running)
        if (already_running and not review_status and any(
                c["answered_turns"] < c["planned_turns"] and not c["error_turns"] for c in data["lanes"].values())):
            print("Resuming the interrupted pilot from saved answers", flush=True)
            data, review_status = run_stage(review, stage, questions, already_running=False)
        if review_status or data["paired"]["reviewed_questions"] != len(questions):
            raise RuntimeError(f"{stage} has incomplete paired answers or grades; see progress.json and logs")
        write(review.output / f"report-{stage}.json", data)
        print(f"Completed stage {stage}", flush=True)


if __name__ == "__main__":
    main()
