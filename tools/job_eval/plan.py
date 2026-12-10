"""Create the prospective blinded schedule for issue #16 without reading the labels."""

import hashlib
import json
import random
from pathlib import Path

V0 = Path(__file__).resolve().parent / "v0"
INPUTS_SHA256 = "12210492fd5d5558cf036879d8f0c736a7ff2bfdb87e0cbd6d6434a0e328e81d"
ORDER_SEED = 161210
MODES = {"R": 0, "A": 1, "B": 2}


def trial_plan():
    """Produce the run order without reading answers or invoking a model."""
    data = (V0 / "inputs.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != INPUTS_SHA256:
        raise ValueError("frozen inputs mismatch")
    tasks = json.loads(data)["tasks"]
    rng = random.Random(ORDER_SEED)
    schedule = []
    for task in tasks:
        modes = list(MODES)
        rng.shuffle(modes)
        schedule.append({"id": task["id"], "order": modes})
    return {
        "inputs_sha256": INPUTS_SHA256,
        "seed": ORDER_SEED,
        "schedule": schedule,
        "per_task": {
            "calls": MODES,
            "max_total_tokens": 4096,
            "max_wall_ms": 30000,
            "final_answers": 1,
        },
    }


if __name__ == "__main__":
    print(json.dumps(trial_plan(), indent=2, sort_keys=True))
