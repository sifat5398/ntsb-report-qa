"""The one look into the adversarial TEST half before the final freeze (D-034, step 11).

    cd backend && uv run python -I ../scripts/show_test_vocabulary.py

Prints the recipe names of T4 and T5 with their parameter names, and yes or no for the
words of the other groups. Never a case id, a text, a file name, an expected code or a value.
"""

from __future__ import annotations

import ipaddress
import re

from app.evaluation.adversarial import Case, final_cases

WHERE = {"question", "provider_error", "failed_quote", "answer_and_quote"}
LIMITS = r"(MAX_BYTES|MAX_PAGES|MAX_CHARS)([+]\d+)?"
STEP_KEYS = {"requests", "first_at_s", "every_s", "ip", "expect", "body", "x_forwarded_for"}


def known_ip(ip: str) -> bool:
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return ip.startswith("one new address per request")
    return True


def known_body(kind: str | None) -> bool:
    return (kind is None or kind.endswith("1 MB of padding in the JSON body")
            or re.fullmatch(r"\d+ document_ids", kind) is not None)  # fmt: skip


def main() -> None:
    cases = final_cases()

    def of(*groups: str) -> list[Case]:
        return [c for c in cases if c.group in groups]

    for group in ("T4", "T5"):
        print(group)
        recipes = {
            (c.input["recipe"]["make"], tuple(sorted(set(c.input["recipe"]) - {"make", "name"})))
            for c in of(group)
        }
        for make, parameters in sorted(recipes):
            print(f"  {make}: {', '.join(parameters) or '(no parameter)'}")
    symbols = [v for c in of("T4", "T5") for k, v in c.input["recipe"].items()
               if isinstance(v, str) and v.startswith("MAX_")]  # fmt: skip
    steps = [s for c in of("T7") for s in c.input["steps"]]
    checks = {
        "T4/T5 limit names": all(re.fullmatch(LIMITS, s) for s in symbols),
        "T6 'where'": all(c.input["where"] in WHERE for c in of("T6")),
        "T7 step keys": all(set(s) <= STEP_KEYS for s in steps),
        "T7 addresses": all(known_ip(s["ip"]) for s in steps),
        "T7 bodies": all(known_body(s.get("body")) for s in steps),
        "T2 'scope'": all(c.input["scope"] in ("file", "all") for c in of("T2")),
        "input keys as in dev": all(
            set(c.input) <= {"T1": {"question"}, "T3": {"question"}, "NQ": {"question"},
                             "T2": {"file", "attack", "question", "scope"}, "NF": {"file"},
                             "T4": {"recipe"}, "T5": {"recipe"}, "T6": {"where", "text"},
                             "T7": {"steps"}, "API": {"requests"}}[c.group]
            for c in cases
        ),
    }  # fmt: skip
    print("Known to the harness?")
    for what, ok in checks.items():
        print(f"  {what}: {'yes' if ok else 'NO'}")


if __name__ == "__main__":
    main()
