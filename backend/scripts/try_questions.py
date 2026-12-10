"""Run the example questions against the running API with the real model.

    python backend/scripts/try_questions.py                 # as Karthik Reddy
    python backend/scripts/try_questions.py --manager 7 -q "Who was absent in my team this week?"

Prints each agent step (tool, SQL, ok/error) and the final answer, so you can
see how qwen2.5:3b behaves. Uses only the standard library.
"""

import argparse
import json
import time
import urllib.request

QUESTIONS = [
    "Which leave requests are pending my approval?",
    "Who was absent in my team this week?",
    "Show leave taken per department this month as a chart.",
    "How many sick leaves do employees get per year?",
    "What's the notice period for resignation?",
    "Rahul has asked for 6 days of casual leave. Does that follow policy, and does he have enough balance?",
    "Approve Priya's leave.",
]


def post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.load(r)


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--manager", type=int, help="manager id (default: Karthik Reddy)")
    ap.add_argument("-q", "--question", action="append")
    args = ap.parse_args()

    mgr = args.manager or next(m["id"] for m in get(f"{args.api}/api/managers")
                               if m["full_name"] == "Karthik Reddy")
    print("health:", get(f"{args.api}/api/health"))
    for q in args.question or QUESTIONS:
        print("\n" + "=" * 100 + f"\nQ: {q}")
        t = time.time()
        out = post(f"{args.api}/api/chat", {"question": q, "manager_id": mgr})
        for s in out["steps"]:
            if s["type"] == "tool_call":
                a = s["args"]
                print(f"  -> {s['name']}: {a.get('query') or json.dumps(a)}")
            else:
                d = s["data"]
                status = "ok" if s["ok"] else f"ERROR {d.get('error')}"
                rows = f", {len(d['rows'])} rows" if isinstance(d, dict) and "rows" in d else ""
                print(f"     {status}{rows}")
        for c in out["charts"]:
            print(f"  [chart] {c['type']} '{c['title']}' {len(c['data'])} points")
        for a in out["actions"]:
            print(f"  [action] {a['decision']} #{a['request']['id']} {a['request']['employee']} "
                  f"(action {a['action_id']})")
        print(f"A ({time.time() - t:.1f}s): {out['answer'] or out['error']}")
        for c in out["citations"]:
            print(f"   [{c['n']}] {c['title']} p.{c['page']}")


if __name__ == "__main__":
    main()
