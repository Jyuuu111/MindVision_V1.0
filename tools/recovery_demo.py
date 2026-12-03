"""Submit or resume a fictional local-model task through the normal HTTP API."""
import argparse
import getpass
import json
import os
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

SOURCES = [
    {"title": "虚构演示材料 · 展厅开放通知",
     "excerpt": "演示展厅将于 6 月 12 日上午 10 时开放，入口设在东门。"},
    {"title": "虚构演示材料 · 展览登记表",
     "excerpt": "本次演示共登记 24 件展品，其中 18 件公开陈列。"},
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:3000")
    parser.add_argument("--user", default="admin")
    parser.add_argument("--run-id", help="查看已有任务")
    parser.add_argument("--request-id", help="新任务幂等编号，同一编号可安全重复提交")
    parser.add_argument("--member", action="append", default=[], help="追加已登记的专项成员，例如 content_rationality")
    parser.add_argument("--resume", action="store_true", help="继续已有任务")
    parser.add_argument("--confirm-retry", action="store_true", help="确认单独重做结果未知的调用")
    parser.add_argument("--wait", action="store_true", help="等待任务交付、暂停或需要处理")
    args = parser.parse_args()
    if urlsplit(args.origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("演示使用本机部署地址。")
    if (args.resume and not args.run_id) or (args.confirm_retry and not args.resume):
        parser.error("恢复需要 --run-id，确认重试需要 --resume。")
    token = None

    def api(path, body=None):
        payload = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        with urlopen(Request(args.origin.rstrip("/") + "/mindvision-api" + path, payload, headers), timeout=30) as resp:
            return json.load(resp)

    password = os.environ.get("MINDVISION_DEMO_PASSWORD") or getpass.getpass("登录密码: ")
    token = api("/auth/login", {"username": args.user, "password": password})["token"]
    path = "/professional/runs"
    if args.run_id:
        path += "/" + args.run_id
        run = api(path + "/resume", {"confirm_retry": args.confirm_retry}) if args.resume else api(path)
    else:
        key = args.request_id or "demo-" + uuid4().hex
        print("request_id", key, flush=True)
        run = api(path, {"request_id": key, "workflow_type": "verification", "evidence_policy": "provided_only",
                         "model_profile": "local_ollama", "pause_after_evidence": True,
                         "goal": "根据两份虚构演示材料，核对展厅开放时间和公开陈列的展品数量。逐项引用原文。",
                         "sources": SOURCES, "extra_roles": args.member})
        path += "/" + run["run_id"]
    print(args.origin.rstrip("/") + "/tasks/" + run["run_id"], flush=True)
    deadline = time.monotonic() + 600
    previous = None
    while True:
        state = (run["status"], run["current_step"])
        if state != previous:
            print(*state, flush=True)
            previous = state
        if not args.wait or run["status"] not in {"queued", "running"}:
            break
        if time.monotonic() > deadline:
            raise SystemExit("等待超时，可按原任务号继续查询。")
        time.sleep(1)
        run = api(path)
    print(json.dumps(run["operations"], ensure_ascii=False, indent=2))
    if run.get("error"):
        print(run["error"])
    if run["status"] == "completed":
        print(run["result"]["summary"])
    return 1 if run["status"] == "failed" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except HTTPError as exc:
        print("HTTP", exc.code, exc.read(1200).decode(errors="replace"), file=sys.stderr)
        sys.exit(1)
