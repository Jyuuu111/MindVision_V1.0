"""Rich, deterministic renderers for V2 evidence reports.

The V2 report is deliberately rendered from the *evidence envelope* rather
than from the audit log alone.  Search MCP records are normalized into source
cards, a timeline and an evidence appendix.  The renderer never evaluates
HTML supplied by a provider and never embeds remote resources, so a report
can be opened offline without leaking a user's query or loading third-party
content.
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlparse


_URL_RE = re.compile(r"^https?://", re.I)
_MAX_SOURCES = 40
# Keep the complete provider article for ordinary news results.  A generous
# cap protects the PDF from an accidental multi-megabyte provider payload;
# the JSON tool_history remains the lossless source of truth.
_MAX_BODY_CHARS = 12000


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _parse_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return None
    return None


def _walk(value: Any) -> Iterable[Any]:
    """Yield nested JSON values without making assumptions about MCP SDKs."""
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _content_values(call: dict[str, Any]) -> Iterable[Any]:
    structured = call.get("structured_content")
    if structured is not None:
        yield structured
    for item in call.get("content") or []:
        parsed = _parse_json(item.get("text") if isinstance(item, dict) else item)
        yield parsed if parsed is not None else item


def _domain(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _source_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract normalized source rows from web-search and retrieval calls."""
    structured = report.get("evidence_items")
    knowledge = report.get("knowledge_evidence")
    if isinstance(structured, list):
        rows: list[dict[str, Any]] = []
        structured_items = [item for item in structured if isinstance(item, dict) and item.get("relevance_status") != "excluded"]
        if isinstance(knowledge, list):
            structured_items.extend(item for item in knowledge if isinstance(item, dict) and item.get("relevance_status") != "excluded")
        for item in structured_items[:_MAX_SOURCES]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            text = str(item.get("content") or item.get("text") or item.get("excerpt") or "").strip()
            document_id = str(item.get("document_id") or item.get("chunk_id") or "").strip()
            if not (_URL_RE.match(url) or text or document_id):
                continue
            rows.append({
                "url": url,
                "title": str(item.get("title") or item.get("name") or document_id or _domain(url) or "未命名证据"),
                "content": text,
                "published_date": str(item.get("published_date") or item.get("published_at") or item.get("date") or ""),
                "source_type": str(item.get("source_type") or item.get("source") or "retrieval"),
                "score": item.get("score"),
                "provider": str(item.get("provider") or ""),
                "document_id": document_id,
            })
        return rows
    rows: dict[str, dict[str, Any]] = {}
    for call in report.get("tool_history") or []:
        if not isinstance(call, dict) or call.get("is_error"):
            continue
        for value in _content_values(call):
            for item in _walk(value):
                if not isinstance(item, dict):
                    continue
                raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
                text = str(item.get("content") or item.get("text") or raw.get("content") or "").strip()
                url = str(item.get("url") or item.get("source_url") or item.get("link") or "").strip()
                # Search MCP uses results[], while the knowledge MCP can return
                # an uploaded document without a public URL.  Keep that
                # evidence visible, but never invent a URL for it.
                is_knowledge = call.get("tool") == "hybrid_search" and bool(text or item.get("document_id"))
                if not _URL_RE.match(url) and not is_knowledge:
                    continue
                title = str(item.get("title") or item.get("name") or item.get("document_id") or _domain(url)).strip()
                date = item.get("published_date") or item.get("date") or item.get("published_at")
                key = url.split("#", 1)[0] if url else f"knowledge:{item.get('document_id') or title}:{text[:80]}"
                row = rows.setdefault(key, {
                    "url": url,
                    "title": title,
                    "content": text,
                    "published_date": str(date or ""),
                    "source_type": str(item.get("source_type") or call.get("tool") or "retrieval"),
                    "score": item.get("score"),
                    "provider": str(item.get("provider") or call.get("server") or ""),
                })
                # A duplicate result can enrich a sparse retrieval result.
                for field in ("title", "content", "published_date", "score", "provider"):
                    if not row.get(field) and item.get(field):
                        row[field] = item[field]
    return list(rows.values())[:_MAX_SOURCES]


def _date_key(value: Any) -> str:
    text = str(value or "")
    return text if text else "9999-99-99"


def _human_date(value: Any) -> str:
    text = str(value or "")
    return text.replace("T", " ").replace("+08:00", "")[:19] or "未声明"


def _inline(text: str) -> str:
    """Small Markdown inline subset; all user/provider text is escaped first."""
    escaped = _esc(text)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2" rel="noreferrer noopener">\1</a>', escaped)
    return escaped


def _markdown_html(markdown: str) -> str:
    """Render the report's authored Markdown without trusting raw HTML."""
    lines = str(markdown or "").splitlines()
    output: list[str] = []
    in_list = False
    in_table = False
    in_code = False
    code_lines: list[str] = []
    for raw in lines:
        line = raw.strip()
        if line.startswith("```"):
            if in_code:
                output.append('<pre class="evidence-text">' + _esc("\n".join(code_lines)) + '</pre>')
                code_lines = []
            elif in_list:
                output.append("</ul>")
                in_list = False
            in_code = not in_code
            continue
        if in_code:
            code_lines.append(raw)
            continue
        if not line:
            if in_list:
                output.append("</ul>")
                in_list = False
            if in_table:
                output.append("</tbody></table>")
                in_table = False
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                continue
            if not in_table:
                output.append('<table class="md-table"><thead><tr>')
                output.extend(f"<th>{_inline(cell)}</th>" for cell in cells)
                output.append("</tr></thead><tbody>")
                in_table = True
            else:
                output.append("<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in cells) + "</tr>")
            continue
        if in_table:
            output.append("</tbody></table>")
            in_table = False
        heading = re.match(r"^(#{1,4})\s+(.+)$", line)
        if heading:
            if in_list:
                output.append("</ul>")
                in_list = False
            level = min(len(heading.group(1)) + 1, 5)
            label = re.sub(r"^\d+(?:\.\d+)*\.?(?:\s+)", "", heading.group(2))
            output.append(f"<h{level}>{_inline(label)}</h{level}>")
            continue
        bullet = re.match(r"^(?:[-*]|\d+\.)\s+(.+)$", line)
        if bullet:
            if not in_list:
                output.append('<ul class="md-list">')
                in_list = True
            output.append(f"<li>{_inline(bullet.group(1))}</li>")
            continue
        if in_list:
            output.append("</ul>")
            in_list = False
        if line.startswith("> "):
            output.append(f"<blockquote>{_inline(line[2:])}</blockquote>")
        else:
            output.append(f"<p>{_inline(line)}</p>")
    if in_code:
        output.append('<pre class="evidence-text">' + _esc("\n".join(code_lines)) + '</pre>')
    if in_list:
        output.append("</ul>")
    if in_table:
        output.append("</tbody></table>")
    return "\n".join(output)


def _analysis_markdown(markdown: str) -> str:
    """Keep only reader-facing analysis when embedding authored Markdown.

    Evidence cards, timelines and source statistics are rendered from the
    structured envelope below.  Runtime/audit sections are intentionally not
    copied into HTML/PDF, while the original Markdown and tool history remain
    available in the internal JSON artifact.
    """
    if "# MindVision V2" not in markdown:
        return markdown
    wanted = (
        # Current Harness headings.
        "管理摘要", "核心结论与处置判断", "传播态势与公众反应",
        "主张—来源对应", "补充背景资料", "风险态势、预测与管理建议",
        "数据边界",
        # Legacy V2 headings kept readable for reports already persisted.
        "摘要与核心发现", "研判结论与证据边界", "趋势判断与后续预测",
        "风险态势与后续预测", "数据质量与局限", "数据缺口与复核建议",
    )
    result: list[str] = []
    include = False
    internal_markers = (
        "运行 ID", "工作流路由", "MCP", "tool_history", "工具调用", "JSON 文件",
        "传播数据状态", "公众反应/情绪数据状态", "not_collected",
    )
    for line in markdown.splitlines():
        if line.startswith("## "):
            include = any(label in line for label in wanted)
        if include and not any(marker in line for marker in internal_markers):
            result.append(line)
    return "\n".join(result)


def _tool_rows(report: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for call in report.get("tool_history") or []:
        if not isinstance(call, dict):
            continue
        latency = call.get("latency_ms")
        rows.append({
            "tool": str(call.get("tool") or "unknown"),
            "server": str(call.get("server") or "-"),
            "status": "失败" if call.get("is_error") else ("完成" if call.get("tool") == "save_report" else "返回结果"),
            "latency": f"{float(latency):.0f} ms" if latency is not None else "—",
            "sources": str(call["source_count"]) if call.get("source_count") is not None else "未记录",
            "attempt": str(call.get("attempt") or 1),
        })
    return rows


def _management_excerpt(body: Any, query: str = "", title: str = "") -> str:
    """Keep the query-relevant part of a long provider page for managers."""
    text = str(body or "未返回正文摘录.")
    if len(text) <= 2800:
        return text
    normalized = re.sub(r"\s+", "", str(query or "")).lower()
    alnum = set(re.findall(r"[a-z0-9][a-z0-9_-]{1,}", normalized))
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
    terms = set(alnum)
    terms.update(cjk[index:index + 2] for index in range(max(0, len(cjk) - 1)))
    terms.update(token for token in re.findall(r"[\u4e00-\u9fff]{2,}", str(title or "")) if len(token) <= 8)
    terms -= {"消息", "新闻", "最新", "分析", "能够", "可以", "是否", "关于"}
    pieces = [piece.strip() for piece in re.split(r"(?<=[。！？；\n])", text) if piece.strip()]
    relevant = [piece for piece in pieces if any(term and term in piece.lower() for term in terms)]
    selected = relevant or pieces[:]
    result: list[str] = []
    size = 0
    for piece in selected:
        if piece in result:
            continue
        if result and size + len(piece) > 2800:
            break
        result.append(piece)
        size += len(piece)
    return "".join(result)[:2800] or text[:2800]


def _source_section(rows: list[dict[str, Any]], query: str = "") -> str:
    if not rows:
        return '<div class="empty">本次检索没有解析到带 URL 的公开来源；请补充可公开复核的来源。</div>'
    parts = ['<div class="source-grid">']
    for index, row in enumerate(rows, 1):
        body = _management_excerpt(row.get("content") or "未返回正文摘录。", query, str(row.get("title") or ""))
        raw_source_type = str(row.get("source_type") or "").lower()
        source_type = "公开网页" if raw_source_type in {"webpage", "web_search", "search_news", "news"} else (row.get("source_type") or "公开来源")
        paragraphs = ''.join(f'<p>{_esc(paragraph)}</p>' for paragraph in str(body)[:_MAX_BODY_CHARS].splitlines() if paragraph.strip())
        truncated = '<p class="empty">原文较长，当前页面仅展示与研判主题相关的摘录；请打开原文完成复核。</p>' if len(str(body)) > _MAX_BODY_CHARS else ''
        parts.append(
            '<article class="source-card">'
            f'<div class="source-index">证据 {index:02d} · {_esc(source_type)}</div>'
            f'<h3>{_esc(row.get("title"))}</h3>'
            f'<div class="source-meta">{_esc(_domain(row.get("url", "")))} · 发布：{_esc(_human_date(row.get("published_date")))}</div>'
            f'{paragraphs}{truncated}'
            + (f'<a class="source-link" href="{_esc(row.get("url"))}" rel="noreferrer noopener">打开原文（{_esc(row.get("url"))}）</a>'
               if row.get("url") else '<span class="source-link">内部知识库证据（无公开 URL）</span>')
            + '</article>'
        )
    parts.append("</div>")
    return "\n".join(parts)


def render_html(report: dict[str, Any]) -> str:
    """Return a polished, self-contained HTML report.

    ``report`` is intentionally the same envelope persisted to JSON by
    Report MCP.  This means HTML/PDF and JSON have one source of truth and
    the full provider evidence remains available in ``tool_history``.
    """
    report = report if isinstance(report, dict) else {}
    rows = _source_rows(report)
    public_rows = [row for row in rows if _URL_RE.match(str(row.get("url") or ""))]
    domains = sorted({_domain(row.get("url", "")) for row in public_rows if _domain(row.get("url", ""))})
    dates = sorted({str(row.get("published_date")) for row in public_rows if row.get("published_date")})
    source_stats = report.get("source_stats") if isinstance(report.get("source_stats"), dict) else {}
    official_ratio_value = source_stats.get("official_source_ratio")
    official_ratio = (float(official_ratio_value) * 100) if isinstance(official_ratio_value, (int, float)) else None
    government_ratio = source_stats.get("government_domain_ratio")
    propagation = report.get("propagation") if isinstance(report.get("propagation"), dict) else {}
    sentiment = report.get("sentiment") if isinstance(report.get("sentiment"), dict) else {}
    forecast = report.get("forecast") if isinstance(report.get("forecast"), dict) else {}
    claims = report.get("claim_sources") if isinstance(report.get("claim_sources"), list) else []
    query = str(report.get("query") or "未提供查询主题")
    raw_title = str(report.get("title") or "").strip()
    report_kind = str(report.get("report_kind") or report.get("workflow_type") or "").lower()
    is_verification = report_kind in {"verification", "fact_check", "truth"} or (not report_kind and "事实核查" in raw_title)
    report_label = "真假研判" if is_verification else "舆情分析"
    generic_titles = {"舆情分析与事实核查报告", "多源舆情分析报告", "舆情证据分析报告"}
    title = raw_title if raw_title and raw_title not in generic_titles else f"MindVision V2 {report_label}报告"
    summary = str(
        report.get("summary")
        or report.get("verdict")
        or report.get("conclusion")
        or "本报告基于实际检索结果生成；未返回的指标不会被系统补写。"
    )
    markdown = str(report.get("markdown") or report.get("content") or "")
    timeline = ''.join(
        f'<li><time>{_esc(_human_date(row.get("published_date")))}</time><span>{_esc(row.get("title"))}</span><em>{_esc(_domain(row.get("url", "")))}</em></li>'
        for row in sorted((row for row in rows if row.get("published_date")), key=lambda row: _date_key(row.get("published_date")))
    ) or '<li class="empty">未获得可排序的发布时间</li>'
    claims_html = ''.join(
        f'<article class="claim-card"><h3>{_esc(item.get("claim") or "待核验主张")}</h3>'
        f'<p>检索关联覆盖率：<strong>{float(item.get("coverage") or 0):.0%}</strong>（不代表事实已被证实）</p>'
        f'<p class="claim-links">绑定来源：{_esc("；".join(str(url) for url in item.get("source_urls") or []) or "未绑定公开来源")}</p></article>'
        for item in claims if isinstance(item, dict)
    ) or '<p class="empty">本次报告未形成可展示的主张—来源对应。</p>'
    analysis_markdown = _analysis_markdown(markdown)
    markdown_html = _markdown_html(analysis_markdown) if analysis_markdown.strip() else '<p class="empty">本次任务没有额外的趋势分析摘要。</p>'
    generated = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    generated_display = _human_date(report.get("generated_at")) if report.get("generated_at") else generated
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="generator" content="MindVision V2 Report MCP"><title>{_esc(title)}</title>
<style>
@page {{ size:A4; margin:18mm 16mm 18mm 16mm; @bottom-left {{ content:"MindVision V2 · 管理层简报"; color:#7a879a; font-size:8pt; }} @bottom-right {{ content:"第 " counter(page) " 页"; color:#7a879a; font-size:8pt; }} }}
* {{ box-sizing:border-box }} body {{ margin:0; color:#1b2940; font-family:"Noto Sans CJK SC","Microsoft YaHei",Arial,sans-serif; font-size:10pt; line-height:1.62; background:#fff }}
h1 {{ font-size:25pt; line-height:1.2; margin:0 0 9pt; letter-spacing:-.4pt }} h2 {{ margin:22pt 0 9pt; font-size:16pt; color:#173b78; border-left:4px solid #3674d9; padding-left:8pt }} h3 {{ margin:6pt 0; font-size:11.5pt; color:#1a3764 }}
.cover {{ padding:21pt 23pt; background:linear-gradient(135deg,#132d5c,#2866b8); color:#fff; border-radius:12pt; margin-bottom:17pt }} .cover .eyebrow {{ font-size:9pt; opacity:.8; letter-spacing:1.4pt; text-transform:uppercase }} .cover .query {{ font-size:12pt; opacity:.9; margin-top:6pt }} .meta {{ margin-top:15pt; display:grid; grid-template-columns:repeat(3,1fr); gap:8pt }} .meta div {{ background:rgba(255,255,255,.12); padding:8pt 10pt; border-radius:7pt }} .meta b {{ display:block; font-size:8pt; opacity:.75; font-weight:400 }}
.callout {{ background:#f3f7ff; border:1px solid #d5e3fa; border-radius:8pt; padding:11pt 13pt; page-break-inside:avoid }} .metric-grid {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:7pt; margin:13pt 0 }} .metric {{ border:1px solid #dbe3ee; border-radius:8pt; padding:9pt 10pt; background:#fff; min-width:0 }} .metric b {{ display:block; color:#173b78; font-size:17pt }} .metric span {{ color:#728096; font-size:8pt }}
.timeline {{ list-style:none; padding:0; margin:8pt 0 }} .timeline li {{ display:grid; grid-template-columns:110pt 1fr 120pt; gap:7pt; padding:6pt 0; border-bottom:1px solid #edf0f5; page-break-inside:avoid }} .timeline time {{ color:#52739e; font-variant-numeric:tabular-nums }} .timeline em {{ color:#738198; font-style:normal; font-size:8.5pt }}
.source-grid {{ display:grid; grid-template-columns:minmax(0,1fr); gap:9pt; width:100%; min-width:0 }} .source-card {{ width:100%; min-width:0; border:1px solid #dbe3ee; border-radius:8pt; padding:10pt; background:#fbfcff; page-break-inside:auto }} .source-card h3 {{ page-break-after:avoid }} .source-index {{ color:#3674d9; font-size:8pt; font-weight:700; letter-spacing:.3pt }} .source-meta {{ color:#71809a; font-size:8.5pt; margin-bottom:5pt }} .source-card p {{ margin:6pt 0; white-space:pre-wrap; overflow-wrap:anywhere; word-break:break-word; text-align:justify }} .source-link {{ color:#1c62bb; font-size:8.5pt; overflow-wrap:anywhere; word-break:break-word; text-decoration:none }}
table {{ width:100%; border-collapse:collapse; margin:8pt 0 12pt; font-size:9pt; page-break-inside:auto }} th {{ background:#edf4ff; color:#204b86; text-align:left; font-weight:700 }} th,td {{ border:1px solid #dbe3ee; padding:6pt 7pt; vertical-align:top }} tr {{ page-break-inside:avoid }} .status-True {{ color:#15805c; font-weight:700 }} .status-False {{ color:#b64444; font-weight:700 }}
.md-table {{ font-size:9pt }} .md-list {{ padding-left:18pt }} code {{ color:#173b78; background:#eef3fb; padding:1pt 3pt; border-radius:3pt }} .evidence-text {{ white-space:pre-wrap; overflow-wrap:anywhere; font-family:"Noto Sans CJK SC","Microsoft YaHei",Arial,sans-serif; font-size:9.2pt; line-height:1.58; color:#25364f; background:#f8faff; border-left:3pt solid #b7cbed; padding:8pt 10pt; margin:6pt 0; }} a {{ color:#1c62bb }} .empty {{ color:#7e899a; font-style:italic }} .management-analysis, .claim-card {{ page-break-inside:avoid }} .claim-card {{ border:1px solid #dbe3ee; border-radius:8pt; padding:9pt 11pt; margin:8pt 0; background:#fbfcff }} .claim-card h3 {{ margin:0 0 4pt }} .claim-card p {{ margin:3pt 0 }} .claim-links {{ overflow-wrap:anywhere; word-break:break-word }} .disclaimer {{ color:#68778d; font-size:8.5pt; border-top:1px solid #dbe3ee; padding-top:8pt; margin-top:22pt }}
@media print {{ .cover {{ -webkit-print-color-adjust:exact; print-color-adjust:exact }} }}
</style></head><body>
<section class="cover"><div class="eyebrow">MINDVISION V2 · 管理层简报</div><h1>{_esc(title)}</h1><div class="query">研判主题：{_esc(query)}</div><div class="meta"><div><b>生成时间</b>{_esc(generated_display)}</div></div></section>
<div class="callout"><strong>核心结论</strong><br>{_esc(summary)}</div>
<div class="metric-grid"><div class="metric"><b>{len(rows)}</b><span>可核验证据</span></div><div class="metric"><b>{len(domains)}</b><span>公开来源域名</span></div><div class="metric"><b>{f'{official_ratio:.0f}%' if official_ratio is not None else '未判定'}</b><span>一手官方来源占比</span></div></div>
<section class="management-analysis"><h2>一、管理层结论与建议</h2>{markdown_html}</section>
<h2>二、新闻时间线与传播线索</h2><ol class="timeline">{timeline}</ol>
<h2>三、关键证据与原文摘录</h2><p>以下证据来自本次实际检索结果，已按研判主题提取相关段落；管理人员可通过原文链接进行复核。</p>{_source_section(rows, query)}
<h2>四、传播态势与公众反应</h2><div class="callout"><strong>传播数据</strong><br>{_esc(propagation.get("message") or "未采集到可审计的传播量数据，不进行估算。")}<br><br><strong>公众反应</strong><br>{_esc(sentiment.get("message") or "未采集到可审计的评论样本，不生成情绪比例。")}</div>
<h2>五、主张—来源对应</h2>{claims_html}
<h2>六、来源边界与复核提示</h2><p class="disclaimer">本报告只陈述当前检索窗口内可由来源支持的内容。未检索到的阅读量、评论量、转发量或情绪比例不会被推测填充；政府域名页面也不自动等同于一手官方来源。系统运行记录不在本管理报告中展示。</p>
</body></html>'''


def validate_pdf(pdf_path: Path) -> dict[str, Any]:
    """Validate page count, extractable text and blank-page risk."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists() or pdf_path.stat().st_size == 0:
        raise RuntimeError(f"PDF artifact is missing or empty: {pdf_path}")
    pages = []
    checker = "none"
    try:
        import fitz  # PyMuPDF
        document = fitz.open(str(pdf_path))
        checker = "pymupdf"
        for page in document:
            text = page.get_text("text") or ""
            pages.append({"chars": len(text.strip()), "images": len(page.get_images(full=True))})
        document.close()
    except ImportError:
        try:
            from pypdf import PdfReader
            checker = "pypdf"
            reader = PdfReader(str(pdf_path))
            for page in reader.pages:
                text = page.extract_text() or ""
                pages.append({"chars": len(text.strip()), "images": 0})
        except ImportError as exc:
            raise RuntimeError("PDF validation requires PyMuPDF or pypdf") from exc
    blank_pages = [index + 1 for index, page in enumerate(pages) if page["chars"] == 0 and page["images"] == 0]
    result = {"valid": bool(pages) and not blank_pages, "checker": checker, "page_count": len(pages), "text_chars": sum(page["chars"] for page in pages), "blank_pages": blank_pages}
    if not result["valid"]:
        raise RuntimeError(f"PDF validation failed: {result}")
    return result


def render_pdf(html_path: Path, pdf_path: Path) -> dict[str, Any]:
    """Render HTML with WeasyPrint and fail loudly when PDF support is absent."""
    html_path, pdf_path = Path(html_path), Path(pdf_path)
    if not html_path.exists():
        raise FileNotFoundError(html_path)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from weasyprint import HTML
    except ImportError as exc:
        raise RuntimeError("WeasyPrint is required for Chinese V2 PDF output; no ASCII fallback is allowed") from exc
    try:
        HTML(filename=str(html_path), base_url=str(html_path.parent)).write_pdf(str(pdf_path))
    except Exception as exc:
        raise RuntimeError(f"WeasyPrint failed to render V2 report: {exc}") from exc
    return validate_pdf(pdf_path)
