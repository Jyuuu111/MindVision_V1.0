"""Report MCP service using MCP SDK 2.x with idempotent writes."""
from __future__ import annotations
import hashlib
import html
import io
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse
from mcp.server import MCPServer
from report_render import (
    render_html as render_rich_html,
    render_pdf as render_rich_pdf,
    validate_pdf as validate_rich_pdf,
)

mcp = MCPServer("MindVision Report")
ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(os.getenv("REPORT_MCP_DIR", str(ROOT / "data" / "mcp-reports")))

def _path(report_id: str) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return REPORT_DIR / f"{report_id}.json"


def _artifact_path(report_id: str, suffix: str) -> Path:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    return REPORT_DIR / f"{report_id}.{suffix}"


RICH_TEMPLATE_VERSION = "v2-rich-2026-09-30.3"


def _as_object(value: Any) -> Any:
    """Decode a JSON string returned by an MCP content block when possible."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return value
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return value


def _walk(value: Any) -> Iterable[Any]:
    """Yield nested MCP values without assuming a provider-specific schema."""
    value = _as_object(value)
    yield value
    if isinstance(value, dict):
        for nested in value.values():
            if isinstance(nested, (dict, list, str)):
                yield from _walk(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _walk(nested)


def _call_objects(call: dict) -> Iterable[Any]:
    for key in ("structured_content", "content"):
        raw = call.get(key)
        if isinstance(raw, list):
            for item in raw:
                yield from _walk(item)
        elif raw is not None:
            yield from _walk(raw)


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _host(url: str) -> str:
    try:
        return urlparse(url).netloc or ""
    except ValueError:
        return ""


def _evidence_items(report: dict) -> list[dict[str, Any]]:
    """Normalise search/MCP responses into source cards for all renderers.

    Search providers and the knowledge MCP intentionally have different
    schemas.  The normaliser keeps only fields actually returned by a tool;
    it never invents views, comments, sentiment, or a verdict.
    """
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for call in report.get("tool_history") or []:
        tool = str(call.get("tool") or "unknown")
        for obj in _call_objects(call):
            if not isinstance(obj, dict):
                continue
            raw = obj.get("raw") if isinstance(obj.get("raw"), dict) else {}
            merged = {**raw, **obj}
            title = _clean_text(merged.get("title") or merged.get("name") or merged.get("headline"))
            url = _clean_text(merged.get("url") or merged.get("source_url") or merged.get("link"))
            text = _clean_text(merged.get("content") or merged.get("text") or merged.get("excerpt") or merged.get("snippet"))
            source = _clean_text(merged.get("source") or merged.get("source_name") or merged.get("publisher"))
            date = _clean_text(merged.get("published_date") or merged.get("published_at") or merged.get("date") or merged.get("time"))
            if not (title or url or text):
                continue
            # The top-level search envelope is not itself a source card.  A
            # card needs at least text, URL, or a document identifier.
            doc_id = _clean_text(merged.get("document_id") or merged.get("chunk_id"))
            if not (text or url or doc_id):
                continue
            key = (url, title, text[:120])
            if key in seen:
                continue
            seen.add(key)
            score = merged.get("score")
            rank = merged.get("rank")
            items.append({
                "tool": tool,
                "title": title or (f"{source} 文档" if source else f"{tool} 检索结果"),
                "url": url,
                "host": _host(url),
                "source": source or ("网页检索" if url else "知识库"),
                "published": date,
                "text": text,
                "score": score,
                "rank": rank,
                "document_id": doc_id,
                "source_type": _clean_text(merged.get("source_type")),
                "metrics": {k: merged[k] for k in (
                    "view_count", "views", "read_count", "reads", "share_count",
                    "shares", "comment_count", "comments", "like_count", "likes",
                    "engagement", "platform", "sentiment"
                ) if k in merged},
            })
    # A source URL can be returned in an envelope even if its item has no
    # title/body. Keep it visible as a source reference rather than dropping it.
    known = {item["url"] for item in items if item.get("url")}
    for url in report.get("source_urls") or []:
        url = _clean_text(url)
        if url and url not in known:
            items.append({"tool": "source_index", "title": "检索来源", "url": url,
                          "host": _host(url), "source": "已抓取 URL", "published": "",
                          "text": "", "score": None, "rank": None, "document_id": "",
                          "source_type": "", "metrics": {}})
    return items


def _fmt_date(value: Any) -> str:
    value = _clean_text(value)
    if not value:
        return "未提供"
    return value.replace("T", " ").replace("+08:00", "（东八区）")


def _metric_lines(items: list[dict[str, Any]]) -> list[str]:
    found: dict[str, list[str]] = {}
    labels = {
        "view_count": "阅读量", "views": "阅读量", "read_count": "阅读量", "reads": "阅读量",
        "share_count": "转发量", "shares": "转发量", "comment_count": "评论量", "comments": "评论量",
        "like_count": "点赞量", "likes": "点赞量", "engagement": "互动量", "platform": "平台",
        "sentiment": "情绪字段",
    }
    for item in items:
        for key, value in (item.get("metrics") or {}).items():
            label = labels.get(key, key)
            text = _clean_text(value)
            if text:
                found.setdefault(label, []).append(text)
    if not found:
        return ["本次检索结果未返回阅读量、转发量、评论量、点赞量、平台分布或情绪统计字段；系统不会根据新闻正文臆造这些指标。"]
    return [f"- {label}：{'；'.join(values[:10])}" for label, values in found.items()]


def _management_markdown(markdown: str) -> str:
    """Remove runtime/audit-only sections from the reader-facing Markdown.

    The JSON envelope remains lossless (including ``tool_history``), while
    the Markdown artifact is a management deliverable.  Field matching is
    intentionally tolerant of legacy Markdown such as ``**运行 ID**：``.
    """
    audit_headings = (
        "工具与运行审计", "工具调用与审计", "工具调用与可复核审计", "运行审计",
        "运行摘要（Markdown）", "附录：证据索引",
    )
    audit_markers = (
        "运行 ID", "工作流路由", "MCP 工具调用", "MCP 调用总数",
        "完整 MCP 原始返回", "tool_history",
    )
    output: list[str] = []
    skip = False
    for line in str(markdown or "").splitlines():
        if line.startswith("## "):
            skip = any(heading in line for heading in audit_headings)
        if skip or any(marker in line for marker in audit_markers):
            continue
        output.append(line)
    return "\n".join(output).strip() + "\n"


def _rich_markdown(report: dict) -> str:
    """Build the user-facing evidence report from the persisted tool history."""
    query = _clean_text(report.get("query") or report.get("input")) or "未提供"
    report_kind = _clean_text(report.get("report_kind") or report.get("workflow_type") or "opinion").lower()
    is_verification = report_kind in {"verification", "fact_check", "truth"}
    report_label = "真假研判" if is_verification else "舆情分析"
    run_id = _clean_text(report.get("run_id")) or "未提供"
    route = _clean_text(report.get("route")) or "未指定"
    generated_at = _clean_text(report.get("generated_at")) or datetime.now(timezone.utc).isoformat()
    raw_items = report.get("evidence_items") if isinstance(report.get("evidence_items"), list) else _evidence_items(report)
    # Harness reports use the API-facing names (content/domain/published_date)
    # while the renderer historically used (text/host/published).  Normalize
    # once at the report boundary so JSON, Markdown, HTML and PDF show the
    # same evidence instead of silently dropping the article body.
    items: list[dict[str, Any]] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        item = dict(raw_item)
        item.setdefault("text", item.get("content") or item.get("excerpt") or item.get("snippet") or "")
        item.setdefault("host", item.get("domain") or _host(_clean_text(item.get("url"))))
        item.setdefault("published", item.get("published_date") or item.get("published_at") or item.get("date") or "")
        item.setdefault("source", item.get("provider") or item.get("source_type") or "网页检索")
        item.setdefault("tool", item.get("source_type") or "web_search")
        items.append(item)
    knowledge_items = report.get("knowledge_evidence") if isinstance(report.get("knowledge_evidence"), list) else [item for item in items if item.get("tool") == "hybrid_search"]
    urls = sorted({item["url"] for item in items if item.get("url")})
    domains = sorted({item["host"] for item in items if item.get("host")})
    calls = [call for call in report.get("tool_history") or [] if call.get("tool") != "save_report"]
    explicit_verdict = _clean_text(report.get("verdict") or report.get("conclusion") or report.get("finding"))
    lines = [
        f"# MindVision V2 {report_label}报告",
        "",
        "> 本报告聚焦可核验事实、传播态势、来源边界与管理处置建议；未返回的指标明确标为“未采集”，不以占位数据替代。",
        "",
        "## 1. 执行摘要",
        "",
        f"- **分析主题**：{query}",
        f"- **报告类型**：{report_label}",
        f"- **运行 ID**：`{run_id}`",
        f"- **工作流路由**：`{route}`",
        f"- **生成时间**：{generated_at}",
        f"- **证据条目**：{len(items)} 条（含 {len(urls)} 个实际 URL）",
        f"- **唯一域名**：{len(domains)} 个（{', '.join(domains) if domains else '未识别'}）",
        "",
        "## 2. 研判结论与证据边界",
        "",
        (f"**结构化结论**：{explicit_verdict}" if explicit_verdict else "**结构化结论**：本次运行未返回可直接引用的事实判定字段，以下内容是检索证据与审计摘要，不把搜索命中自动等同于事实结论。"),
        "",
        "建议将结论理解为“证据包”：每条判断都应回到下方的原文、发布时间和 URL 核验。若需要传播量、情绪或趋势结论，必须接入返回相应字段的社交平台/监测数据源。",
        "",
        "## 3. 新闻正文与检索证据",
        "",
    ]
    content_items = [item for item in items if item.get("text")]
    if not content_items:
        lines.append("本次检索没有返回可展示的正文或段落；请补充原始发布页面或可公开复核的来源。")
    for index, item in enumerate(content_items, 1):
        lines.extend([
            f"### 3.{index} {item.get('title') or '未命名来源'}",
            "",
            f"- **来源**：{item.get('source') or '未提供'}",
            f"- **发布时间**：{_fmt_date(item.get('published'))}",
        ])
        if item.get("url"):
            lines.append(f"- **原文 URL**：{item['url']}")
        elif item.get("document_id"):
            lines.append(f"- **知识库文档**：`{item['document_id']}`")
        lines.extend(["", "**抓取正文**：", "", "```text", item["text"], "```", ""])

    lines.extend(["## 4. 事件时间线", ""])
    dated = sorted((item for item in items if item.get("published")), key=lambda item: item.get("published") or "")
    if dated:
        for item in dated:
            lines.append(f"- **{_fmt_date(item.get('published'))}**｜{item.get('title') or '未命名来源'}｜{item.get('source') or '未提供'}")
    else:
        lines.append("检索结果未返回可解析的发布时间，无法在不引入外部数据的情况下生成可靠时间线。")

    lines.extend([
        "",
        "## 5. 来源结构与交叉印证",
        "",
        f"- **实际 URL 数**：{len(urls)}",
        f"- **唯一域名数**：{len(domains)}",
        f"- **官方来源占比**：{float((report.get('source_stats') or {}).get('official_source_ratio') or 0):.1%}（仅按已配置域名规则识别，不能替代人工核验）" if report.get("source_stats") else "- **官方来源占比**：未自动判定（域名是否官方需要来源白名单或人工核验）",
        f"- **跨平台一致性**：{(report.get('source_stats') or {}).get('cross_source_consistency')}" if report.get("source_stats") and (report.get("source_stats") or {}).get("cross_source_consistency") else ("- **跨平台一致性**：未计算（本次响应未提供足够的跨平台同文/转述样本）" if len(domains) < 2 else "- **跨平台一致性**：需基于上述来源正文做逐主张对齐，本版本不以域名数量替代一致性结论"),
        "",
        "## 6. 传播态势与群众反应",
        "",
        *_metric_lines(items),
        "",
        "## 7. 主张—来源对应",
        "",
    ])
    claims = report.get("claim_sources") if isinstance(report.get("claim_sources"), list) else []
    if claims:
        for claim in claims:
            if isinstance(claim, dict):
                lines.append(f"- **主张**：{_clean_text(claim.get('claim')) or query}")
                lines.append(f"  - URL 覆盖率：{float(claim.get('coverage') or 0):.0%}")
                lines.append(f"  - 绑定来源：{', '.join(str(url) for url in (claim.get('source_urls') or [])) or '无'}")
    else:
        lines.append("- 未生成结构化主张列表；请以执行摘要和来源正文为准。")
    lines.extend([
        "",
        "## 8. 补充背景资料",
        "",
    ])
    if knowledge_items:
        for item in knowledge_items[:12]:
            if isinstance(item, dict):
                lines.append(f"- **{_clean_text(item.get('source') or item.get('document_id') or '补充资料')}**：{_clean_text(item.get('text')) or '无可展示正文'}")
    else:
        lines.append("本次运行没有返回可展示的知识库证据。")
    propagation = report.get("propagation") if isinstance(report.get("propagation"), dict) else {}
    sentiment = report.get("sentiment") if isinstance(report.get("sentiment"), dict) else {}
    forecast = report.get("forecast") if isinstance(report.get("forecast"), dict) else {}
    propagation_message = _clean_text(propagation.get("message")) or "未采集到可审计的传播量数据，不进行估算。"
    sentiment_message = _clean_text(sentiment.get("message")) or "未采集到可审计的评论样本，不生成情绪比例。"
    lines.extend([
        "",
        "## 9. 趋势判断与后续预测",
        "",
        _clean_text(forecast.get("assessment")) or "本次工具响应未返回可验证的传播序列、增速、平台分布或情绪时间序列，因此不生成数值化趋势预测。建议后续监测在同一查询下持续采集发布时间、平台、阅读/转发/评论和情绪字段，再计算峰值、扩散速度与情绪转折。",
        f"传播数据：{propagation_message}",
        f"公众反应/情绪：{sentiment_message}",
        "",
        "## 10. 工具调用与审计",
        "",
        "| 工具 | 状态 | 服务 | 尝试次数 | 耗时(ms) | 来源数 |",
        "|---|---|---|---:|---:|---:|",
    ])
    if calls:
        for call in calls:
            status = "失败" if call.get("is_error") else "成功"
            lines.append(f"| `{call.get('tool') or 'unknown'}` | {status} | {call.get('server') or '未提供'} | {call.get('attempt') or 1} | {call.get('latency_ms') or 0} | {call.get('source_count') or 0} |")
    else:
        lines.append("| — | 未执行检索工具 | — | — | — | — |")
    lines.extend([
        "",
        "## 11. 数据质量与局限",
        "",
        "- 本报告只陈述当前检索窗口实际返回的内容；没有来源 URL、正文、发布时间或传播指标时，明确标记为未采集。",
        "- 该报告不是对来源真实性的自动背书；高风险结论仍需人工复核原文、来源资质和发布时间。",
        "",
        "## 附录：证据索引",
        "",
    ])
    if urls:
        lines.extend(f"{index}. {url}" for index, url in enumerate(urls, 1))
    else:
        lines.append("未发现可链接的公开来源；请补充可复核的原始发布页面。")
    return _management_markdown("\n".join(lines))


def _inline_html(text: str) -> str:
    escaped = html.escape(text, quote=True)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"<a href=\"\2\" rel=\"noreferrer\">\1</a>", escaped)
    return escaped


def _markdown_to_html(markdown: str) -> str:
    """Small dependency-free Markdown renderer for report artifacts."""
    out: list[str] = []
    in_code = False
    code_lines: list[str] = []
    in_list = False
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if line.startswith("```"):
            if in_code:
                out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if not line.strip():
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if line.startswith("# "):
            out.append(f"<h1>{_inline_html(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{_inline_html(line[3:])}</h2>")
        elif line.startswith("### "):
            out.append(f"<h3>{_inline_html(line[4:])}</h3>")
        elif line.startswith("- ") or re.match(r"^\d+\. ", line):
            if not in_list:
                out.append("<ul>")
                in_list = True
            item = re.sub(r"^\d+\. ", "", line)[2:] if line.startswith("- ") else re.sub(r"^\d+\. ", "", line)
            out.append(f"<li>{_inline_html(item)}</li>")
        elif line.startswith("> "):
            out.append(f"<blockquote>{_inline_html(line[2:])}</blockquote>")
        elif line.startswith("|"):
            # Preserve tables as readable rows without depending on a parser.
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if all(set(cell) <= {"-", ":", " "} for cell in cells):
                continue
            out.append("<div class='table-row'>" + "".join(f"<span>{_inline_html(cell)}</span>" for cell in cells) + "</div>")
        else:
            out.append(f"<p>{_inline_html(line)}</p>")
    if in_list:
        out.append("</ul>")
    if in_code:
        out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    return "\n".join(out)


def _html_report(report: dict) -> str:
    return render_rich_html(report)


def _minimal_pdf(text: str, path: Path) -> None:
    """Write a dependency-free, valid PDF fallback for minimal images."""
    lines = [line.encode("ascii", "replace").decode("ascii")[:110] for line in text.splitlines()]
    content = ["BT", "/F1 9 Tf", "40 800 Td"]
    for index, line in enumerate(lines[:48]):
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        if index:
            content.append("0 -15 Td")
        content.append(f"({safe}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = io.BytesIO()
    output.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(output.tell())
        output.write(f"{number} 0 obj\n".encode("ascii"))
        output.write(obj)
        output.write(b"\nendobj\n")
    xref = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    path.write_bytes(output.getvalue())


def _validate_pdf(path: Path) -> dict[str, Any]:
    """Validate that the user-facing PDF has readable, non-empty pages."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    page_text = [(page.extract_text() or "").strip() for page in reader.pages]
    blank_pages = [index + 1 for index, text in enumerate(page_text) if len(text) < 20]
    result = {
        "status": "passed" if page_text and not blank_pages else "failed",
        "pages": len(page_text),
        "text_chars": sum(len(text) for text in page_text),
        "blank_pages": blank_pages,
        "validator": "pypdf",
    }
    if result["status"] != "passed":
        raise RuntimeError(f"PDF quality validation failed: {result}")
    return result


def _artifact_paths(report_id: str) -> dict[str, Path]:
    """Return the complete user-facing artifact set for one report."""
    return {
        "json": _path(report_id),
        "md": _artifact_path(report_id, "md"),
        "html": _artifact_path(report_id, "html"),
        "pdf": _artifact_path(report_id, "pdf"),
    }


def _artifacts_are_complete(report_id: str, body: dict[str, Any]) -> bool:
    """Check that a rich report is complete before treating an idempotent save as done."""
    if body.get("template_version") != RICH_TEMPLATE_VERSION:
        return False
    paths = _artifact_paths(report_id)
    if not all(path.exists() for key, path in paths.items() if key != "json"):
        return False
    expected_markdown = _rich_markdown(body)
    if body.get("markdown") != expected_markdown:
        return False
    validation = body.get("artifact_validation")
    if not isinstance(validation, dict):
        return False
    pdf_validation = validation.get("pdf")
    if not isinstance(pdf_validation, dict) or not (
        pdf_validation.get("valid") is True
        or pdf_validation.get("status") in {"passed", "valid"}
    ):
        return False
    try:
        validate_rich_pdf(paths["pdf"])
    except Exception:
        return False
    return True


def _publish_artifacts(
    report_id: str,
    run_id: str,
    body: dict[str, Any],
    *,
    write_json: bool = True,
) -> tuple[dict[str, Any], dict[str, Path], dict[str, Any]]:
    """Render and publish the four artifacts with JSON written last.

    Rendering happens in a private staging directory.  If HTML/PDF rendering or
    PDF validation fails, no target artifact is touched and the caller receives
    an exception.  The JSON file is deliberately replaced last, so its presence
    with the final template/version is the completion marker for the set.
    """
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    target = _artifact_paths(report_id)
    stage_dir = Path(tempfile.mkdtemp(prefix=f".{report_id}.staging-", dir=str(REPORT_DIR)))
    try:
        stage_md = stage_dir / "report.md"
        stage_html = stage_dir / "report.html"
        stage_pdf = stage_dir / "report.pdf"
        stage_json = stage_dir / "report.json"

        markdown = str(body.get("markdown") or _rich_markdown(body))
        stage_md.write_text(markdown, encoding="utf-8")
        stage_html.write_text(_html_report(body), encoding="utf-8")
        # render_pdf validates that the PDF contains text and has no blank page
        # according to report_render.py.  It raises before any publish occurs.
        pdf_validation = render_rich_pdf(stage_html, stage_pdf)
        html_validation = {
            "status": "written",
            "bytes": stage_html.stat().st_size,
        }
        final_body = dict(body)
        final_body["markdown"] = markdown
        final_body["artifact_validation"] = {
            "pdf": pdf_validation,
            "html": html_validation,
        }
        stage_json.write_text(
            json.dumps({"run_id": run_id, "report": final_body}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Publish the presentation artifacts first.  JSON is intentionally the
        # final replace and therefore acts as the durable completion marker.
        os.replace(stage_md, target["md"])
        os.replace(stage_html, target["html"])
        os.replace(stage_pdf, target["pdf"])
        if write_json:
            os.replace(stage_json, target["json"])
        else:
            # save_report appends its success audit row only after this point,
            # then performs the final JSON write itself.
            stage_json.unlink(missing_ok=True)
        return final_body, target, pdf_validation
    except Exception as exc:
        raise RuntimeError(f"Report artifact generation failed; nothing was marked complete: {exc}") from exc
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

@mcp.tool()
async def save_report(run_id: str, report: dict, idempotency_key: str = "") -> dict:
    """Persist one report; repeated idempotency keys cause no duplicate write.

    All presentation artifacts are rendered and validated in staging first.
    Only after that succeeds is the JSON envelope written as the completion
    marker.  A failed PDF render therefore cannot leave a false successful
    ``save_report`` record behind.
    """
    key = idempotency_key or f"{run_id}:save_report"
    report_id = "report_" + hashlib.sha256(key.encode()).hexdigest()[:20]
    path = _path(report_id)
    # The orchestrator sends the compact audit markdown for transport.  The
    # report MCP is the canonical presentation boundary, so expand it from
    # the same tool_history before writing all user-facing artifacts.  This
    # keeps JSON as the lossless envelope while making MD/HTML/PDF equally
    # useful to a reader.
    enriched = dict(report or {})
    enriched["template_version"] = RICH_TEMPLATE_VERSION
    enriched["generated_at"] = enriched.get("generated_at") or datetime.now(timezone.utc).isoformat()
    # The orchestrator cannot include the save operation in the payload sent
    # to this tool (that would be self-referential).  Do not append a success
    # event until the staged PDF has passed validation and all four files can
    # be published.  A stale internal save marker from an older retry is
    # removed so repeated saves never accumulate fake successes.
    history = [
        call for call in (enriched.get("tool_history") or [])
        if isinstance(call, dict) and call.get("tool") != "save_report"
    ]
    enriched["tool_history"] = history
    enriched["markdown"] = _rich_markdown(enriched)
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            existing_report = existing.get("report") if isinstance(existing, dict) else {}
            if isinstance(existing_report, dict) and _artifacts_are_complete(report_id, existing_report):
                return {
                    "report_id": report_id,
                    "status": "already_exists",
                    "path": str(path),
                    "markdown_path": str(_artifact_path(report_id, "md")),
                    "html_path": str(_artifact_path(report_id, "html")),
                    "pdf_path": str(_artifact_path(report_id, "pdf")),
                }
        except (OSError, ValueError, TypeError):
            # A partially-written legacy artifact is safely replaced below.
            pass
        status = "upgraded"
    else:
        status = "saved"
    # Publish only after rendering and validation.  The success marker is
    # appended to the audit history only for this validated, committed save.
    staged_body = dict(enriched)
    staged_body["tool_history"] = list(history)
    try:
        final_body, targets, pdf_validation = _publish_artifacts(
            report_id,
            run_id,
            staged_body,
            write_json=False,
        )
    except Exception:
        # _publish_artifacts leaves the previous complete report untouched and
        # never writes a new JSON marker when rendering fails.
        raise
    final_history = list(history)
    final_history.append({
        "tool": "save_report",
        "server": "report",
        "is_error": False,
        "attempt": 1,
        "latency_ms": None,
        "source_count": 0,
        "artifact": "json+markdown+html+pdf",
        "artifact_status": "published",
    })
    # Keep the completion marker in JSON as the last logical write.  It does
    # not alter the already-rendered Markdown/HTML/PDF, because the renderer
    # intentionally excludes save_report audit rows from the narrative.
    final_body["tool_history"] = final_history
    targets["json"].write_text(
        json.dumps({"run_id": run_id, "report": final_body}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "report_id": report_id,
        "status": status,
        "path": str(targets["json"]),
        "markdown_path": str(targets["md"]),
        "html_path": str(targets["html"]),
        "pdf_path": str(targets["pdf"]),
        "pdf_validation": pdf_validation,
    }

@mcp.tool()
async def get_report(report_id: str) -> dict:
    """Load a saved report."""
    path = _path(report_id)
    if not path.exists():
        raise ValueError(f"report not found: {report_id}")
    return json.loads(path.read_text(encoding="utf-8"))

@mcp.tool()
async def export_report(report_id: str, format: str = "json") -> dict:
    """Export a report, upgrading legacy records through one consistent path.

    A migration never writes JSON/MD/HTML separately.  It uses the same staged
    renderer as ``save_report`` so a requested PDF export cannot leave a JSON
    record that claims a rich template while the PDF is still compact/absent.
    """
    if format not in {"json", "markdown", "html", "pdf"}:
        raise ValueError("format must be json, markdown, html or pdf")
    report = await get_report(report_id)
    body = report.get("report", {})
    if not isinstance(body, dict):
        raise ValueError(f"report body is not an object: {report_id}")
    needs_materialize = not _artifacts_are_complete(report_id, body)
    upgraded = body.get("template_version") != RICH_TEMPLATE_VERSION
    if needs_materialize:
        body = dict(body)
        body["template_version"] = RICH_TEMPLATE_VERSION
        body["generated_at"] = body.get("generated_at") or datetime.now(timezone.utc).isoformat()
        body["markdown"] = _rich_markdown(body)
        final_body, _targets, _pdf_validation = _publish_artifacts(
            report_id,
            str(report.get("run_id") or body.get("run_id") or ""),
            body,
            write_json=True,
        )
        body = final_body
        report["report"] = body
    status = "upgraded" if upgraded else ("materialized" if needs_materialize else "already_exists")
    if format == "json":
        return {"report_id": report_id, "format": format, "status": status, "content": json.dumps(report, ensure_ascii=False)}
    if format == "html":
        path = _artifact_path(report_id, "html")
        return {"report_id": report_id, "format": format, "status": status, "path": str(path)}
    if format == "pdf":
        path = _artifact_path(report_id, "pdf")
        pdf_validation = (body.get("artifact_validation") or {}).get("pdf")
        return {"report_id": report_id, "format": format, "status": status, "path": str(path), "pdf_validation": pdf_validation}
    return {"report_id": report_id, "format": format, "status": status, "content": body.get("markdown") or body.get("content") or str(body)}

app = mcp.streamable_http_app(stateless_http=True)

if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.getenv("REPORT_MCP_PORT", "8103")))
