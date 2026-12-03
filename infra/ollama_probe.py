"""Measure client-visible timings and Ollama's token counters on a synthetic brief."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean
from threading import Barrier
from time import perf_counter
from urllib.request import Request, urlopen


EVENT = """阅读下面两份虚构材料，简要核对开放时间和陈列数量，逐句标引文 [1] 或 [2]。
[1] 演示展厅将于 6 月 12 日上午 10 时开放，入口设在东门。
[2] 本次演示共登记 24 件展品，其中 18 件公开陈列。"""


def stream_reply(base, payload, barrier=None):
    request = Request(base + "/api/chat", json.dumps(payload).encode(),
                      {"Content-Type": "application/json"})
    if barrier is not None:
        barrier.wait()
    start = perf_counter()
    first = final = None
    text = []
    with urlopen(request, timeout=150) as response:
        for line in response:
            item = json.loads(line)
            if "error" in item:
                raise RuntimeError(item["error"])
            delta = item.get("message", {}).get("content", "")
            if delta:
                if first is None:
                    first = perf_counter() - start
                text.append(delta)
            if item.get("done"):
                final = item
    if first is None or not final or not final.get("eval_duration") or not final.get("eval_count"):
        raise RuntimeError("Ollama did not return visible text, a final chunk and token accounting")
    return {
        "first_visible_s": round(first, 4), "elapsed_s": round(perf_counter() - start, 4),
        "output_tokens": final["eval_count"], "prompt_tokens": final.get("prompt_eval_count"),
        "decode_tokens_s": round(final["eval_count"] * 1e9 / final["eval_duration"], 2),
        "load_s": round(final.get("load_duration", 0) / 1e9, 4),
        "stop_reason": final.get("done_reason"), "answer": "".join(text),
    }


def get_json(url):
    with urlopen(url, timeout=5) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--concurrency", nargs="+", type=int, default=[1, 2])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--prompt-file", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not (1 <= args.rounds <= 20 and all(1 <= c <= 8 for c in args.concurrency)):
        parser.error("Choose 1–20 rounds and concurrency between 1 and 8")
    base = args.base_url.rstrip("/")
    prompt = args.prompt_file.read_text(encoding="utf-8-sig") if args.prompt_file else EVENT
    payload = {"model": args.model, "stream": True, "think": False,
               "messages": [{"role": "user", "content": prompt}],
               "options": {"temperature": 0.2, "num_predict": 192}}
    info = {"started_at": datetime.now(timezone.utc).isoformat(), "model": args.model,
            "ollama_version": get_json(base + "/api/version")["version"],
            "prompt": prompt, "synthetic_prompt": not args.prompt_file,
            "rounds": args.rounds, "max_output_tokens": 192}
    info["warm_up"] = stream_reply(base, payload)
    info["model_residency"] = [{k: model.get(k) for k in ("name", "digest", "size_vram", "context_length")}
                               for model in get_json(base + "/api/ps")["models"]
                               if model["name"] == args.model]
    groups = []
    for concurrency in args.concurrency:
        requests = []
        elapsed = 0.0
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            for _ in range(args.rounds):
                # Synchronize the start so responses in one batch really compete.
                barrier = Barrier(concurrency + 1, timeout=10)
                futures = [pool.submit(stream_reply, base, payload, barrier) for _ in range(concurrency)]
                start = perf_counter()
                barrier.wait()
                requests.extend(f.result() for f in futures)
                elapsed += perf_counter() - start
        groups.append({"concurrency": concurrency, "samples": len(requests),
                       "mean_first_visible_s": round(mean(r["first_visible_s"] for r in requests), 4),
                       "mean_elapsed_s": round(mean(r["elapsed_s"] for r in requests), 4),
                       "aggregate_output_tokens_s": round(sum(r["output_tokens"] for r in requests) / elapsed, 2),
                       "requests": requests})
    info["groups"] = groups
    output = json.dumps(info, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
