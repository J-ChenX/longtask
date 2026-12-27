#!/usr/bin/env python3
"""Prepare blinded longtask routing cases and compare two independent presentation orders."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import secrets

import run_skill_evals as ev


def distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=distinct)


def inputs(roots):
    corpus = Path("evals/invocation_cases.json")
    cases, errors = ev.validate_corpus(ev.load_object(roots[1] / corpus))
    if errors:
        raise ValueError("; ".join(errors))
    if (roots[0] / corpus).read_bytes() != (roots[1] / corpus).read_bytes():
        raise ValueError("comparison requires identical corpora")
    files = (corpus, *ev.DISCOVERY_FILES, "scripts/run_skill_evals.py")
    return cases, {"arms": [[ev.file_sha256(root / p) for p in files] for root in roots],
                   "judge": ev.file_sha256(Path(__file__))}


def surface(root):
    def text(name):
        return (root / name).read_text(encoding="utf-8")
    meta = text("skills/longtask/SKILL.md").split("\n---", 1)[0]
    descriptions = [v.removeprefix("description: ") for v in meta.splitlines() if v.startswith("description: ")]
    if len(descriptions) != 1 or not descriptions[0].strip():
        raise ValueError("expected one single-line description")
    modes = text("SKILL.md").split("## 模式参考\n", 1)
    if len(modes) != 2 or not all(f"[{m}]" in modes[1] for m in ev.ENTRIES):
        raise ValueError("missing routing table")
    return descriptions[0], modes[1].split("\n## ", 1)[0].strip()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2).encode() + b"\n"


def packets(roots, cases, seed):
    rng = random.Random(seed)
    variants = [surface(root) for root in roots]
    order = rng.sample(range(len(cases)), len(cases))
    slots = [(arm, reverse) for arm in (0, 1) for reverse in (False, True)]
    rng.shuffle(slots)
    left = rng.randrange(2)
    for i, (arm, reverse) in enumerate(slots + [(left, False), (1 - left, False)]):
        indices = order[::-1] if reverse else order
        ids = {str(n): j for n, j in enumerate(indices, 1)}
        body = {"name": ev.PUBLIC_SKILL, "requests": {k: cases[j]["prompt"] for k, j in ids.items()}}
        modes = ""
        if i < 4:
            body["description"], modes = variants[arm]
        else:
            body["L"], body["R"] = variants[arm][0], variants[1 - arm][0]
        name = f"p{i}" if i < 4 else f"q{i-4}"
        body["ticket"] = hashlib.sha256((seed + name).encode() + encode(body) + modes.encode()).hexdigest()[:16]
        yield name, arm, reverse, ids, body, modes


def prepare(roots, directory):
    cases, binding = inputs(roots)
    seed = secrets.token_hex(16)
    packs = list(packets(roots, cases, seed))
    directory.mkdir(parents=True, exist_ok=False)
    for name, _, _, _, body, modes in packs:
        sub = directory / name
        sub.mkdir()
        (sub / "packet.json").write_bytes(encode(body))
        if modes:
            (sub / "modes.md").write_bytes(modes.encode())
    (directory / "private.json").write_bytes(encode({"inputs": binding, "seed": seed}))


def answers(folder, file, body, keys):
    result = read(folder / file)
    if (not isinstance(result, dict) or set(result) != {"ticket", "answers"}
            or result["ticket"] != body["ticket"] or not isinstance(result["answers"], dict)
            or result["answers"].keys() != set(keys)):
        raise ValueError(f"{folder.name}/{file}: wrong ticket or missing/extra decisions")
    return result["answers"]


def verdict(a, b):
    # Both decisions are already mapped back to the same candidate identities.
    if a == b:
        return ("baseline", "candidate", "tie")[a]
    return "split_tie" if 2 in (a, b) else "order_flip"


def score(roots, directory):
    cases, binding = inputs(roots)
    key = read(directory / "private.json")
    if not isinstance(key, dict) or key.get("inputs") != binding or not isinstance(key.get("seed"), str):
        raise ValueError("inputs changed; collect fresh decisions")
    trials, votes, columns = {}, [], []
    for name, arm, reverse, ids, body, modes in packets(roots, cases, key["seed"]):
        folder = directory / name
        if (folder / "packet.json").read_bytes() != encode(body) or (
                modes and (folder / "modes.md").read_bytes() != modes.encode()):
            raise ValueError(f"{name}: changed packet")
        if not modes:
            raw = answers(folder, "judge.json", body, ids)
            if any(v not in ("L", "R", "=") for v in raw.values()):
                raise ValueError("judge expects L, R or =")
            votes.append({i: {"L": arm, "R": 1 - arm, "=": 2}[raw[k]] for k, i in ids.items()})
            columns.append(dict(Counter(raw.values())))
            continue
        selected = answers(folder, "select.json", body, ids)
        if any(type(v) is not bool for v in selected.values()):
            raise ValueError("select expects booleans")
        routes = answers(folder, "route.json", body, [k for k in ids if selected[k]])
        if any(not isinstance(v, str) or v not in ev.ENTRIES for v in routes.values()):
            raise ValueError("invalid route")
        predictions = {cases[i]["id"]: routes.get(k) for k, i in ids.items()}
        rows = [{"id": k, "selected": v is not None, "skill": ev.PUBLIC_SKILL if v else None,
                 "entry": v} for k, v in predictions.items()]
        metrics, errors = ev.score_classifications(cases, {"results": rows})
        if errors:
            raise ValueError("; ".join(errors))
        bad = [c["id"] for c in cases if predictions[c["id"]] != c["expected_entry"]]
        trials[arm, reverse] = {"packet": name, "metrics": metrics, "errors": bad, "decisions": predictions}
    pairs = {c["id"]: verdict(votes[0][i], votes[1][i]) for i, c in enumerate(cases)}
    out = {"scope": "blind classification diagnostic, not a host run or release gate",
           "cases": len(cases), "pairs": {key: list(pairs.values()).count(key) for key in
                                         ("baseline", "candidate", "tie", "order_flip", "split_tie")},
           "by_case": pairs,
           "positions": columns}
    for arm, name in enumerate(("baseline", "candidate")):
        a, b = trials[arm, False], trials[arm, True]
        changed = [k for k, v in a["decisions"].items() if v != b["decisions"][k]]
        out[name] = {"forward": a, "reverse": b, "changed": changed}
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "score"))
    parser.add_argument("baseline", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    roots = (args.baseline, ev.ROOT)
    try:
        if args.action == "prepare":
            prepare(roots, args.directory)
        else:
            print(json.dumps(score(roots, args.directory), ensure_ascii=False, indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
