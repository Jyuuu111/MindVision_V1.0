from __future__ import annotations

from html import escape
import json
import logging
import re

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def _markdown_to_html(markdown: str) -> str:
    blocks: list[str] = []
    list_items: list[str] = []
    table_rows: list[list[str]] = []
    table_header: list[str] | None = None

    def inline(value: str) -> str:
        text = escape(value)
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
        text = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', text)
        return text

    def flush_list() -> None:
        if list_items:
            blocks.append("<ul>" + "".join(list_items) + "</ul>")
            list_items.clear()

    def flush_table() -> None:
        nonlocal table_header
        if not table_rows:
            return
        head = table_header or table_rows[0]
        body = table_rows if table_header else table_rows[1:]
        blocks.append(
            '<table><thead><tr>'
            + ''.join(f'<th>{inline(cell)}</th>' for cell in head)
            + '</tr></thead><tbody>'
            + ''.join('<tr>' + ''.join(f'<td>{inline(cell)}</td>' for cell in row) + '</tr>' for row in body)
            + '</tbody></table>'
        )
        table_rows.clear()
        table_header = None

    for raw_line in (markdown or "").splitlines():
        line = raw_line.strip()
        if not line:
            flush_list()
            flush_table()
            continue
        if line.startswith("|") and line.endswith("|"):
            flush_list()
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells):
                if table_rows:
                    table_header = table_rows.pop(0)
                continue
            table_rows.append(cells)
            continue
        flush_table()
        if line.startswith("#### "):
            flush_list()
            blocks.append(f"<h4>{inline(line[5:])}</h4>")
        elif line.startswith("### "):
            flush_list()
            blocks.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("## "):
            flush_list()
            blocks.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("# "):
            flush_list()
            blocks.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("- "):
            list_items.append(f"<li>{inline(line[2:])}</li>")
        elif line.startswith("> "):
            flush_list()
            blocks.append(f"<blockquote>{inline(line[2:])}</blockquote>")
        else:
            flush_list()
            blocks.append(f"<p>{inline(line)}</p>")
    flush_list()
    flush_table()
    return "\n".join(blocks)


def render_report_pdf(title: str, markdown: str) -> bytes:
    """Render a readable, self-contained PDF from the persisted report text."""
    from weasyprint import CSS, HTML

    document = HTML(
        string=(
            "<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\">"
            f"<title>{escape(title)}</title><body><main>"
            f"{_markdown_to_html(markdown)}"
            "</main></body></html>"
        )
    )
    stylesheet = CSS(
        string="""
        @page { size: A4; margin: 16mm 14mm 15mm; @bottom-center { content: "MindVision | " counter(page); color: #6b7280; font-size: 9pt; } }
        body { color: #172033; font-family: "Noto Sans CJK SC", "Microsoft YaHei", sans-serif; font-size: 8.6pt; line-height: 1.4; }
        h1 { color: #173f7a; font-size: 18pt; line-height: 1.35; margin: 0 0 12pt; }
        h2 { border-bottom: 1px solid #d9e4f3; color: #173f7a; font-size: 13pt; margin: 10pt 0 5pt; padding-bottom: 4pt; }
        h3 { color: #294d7b; font-size: 11pt; margin: 8pt 0 4pt; }
        h4 { color: #355f8f; font-size: 10pt; margin: 9pt 0 4pt; }
        p { margin: 0 0 4pt; overflow-wrap: anywhere; }
        ul { margin: 0 0 8pt 15pt; padding: 0; }
        li { margin: 1pt 0; }
        blockquote { background: #fff8dc; border-left: 3px solid #d49a00; margin: 10pt 0; padding: 7pt 10pt; }
        table { width: 100%; border-collapse: collapse; margin: 5pt 0 8pt; table-layout: fixed; page-break-inside: auto; }
        thead { display: table-header-group; }
        tr { page-break-inside: avoid; page-break-after: auto; }
        th, td { border: 0.5pt solid #cfd8e6; padding: 3pt 4pt; vertical-align: top; overflow-wrap: anywhere; }
        th { background: #eaf1fb; color: #173f7a; font-weight: 700; }
        td { background: #fff; }
        code { background: #f1f5f9; padding: 1pt 3pt; }
        a { color: #175ea8; text-decoration: none; }
        """
    )
    return document.write_pdf(stylesheets=[stylesheet])


def _s3_client():
    import boto3
    from botocore.config import Config

    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=settings.minio_endpoint,
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key,
        region_name="us-east-1",
        config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 1}),
    )


def _ensure_bucket(client, bucket: str) -> None:
    buckets = {item["Name"] for item in client.list_buckets().get("Buckets", [])}
    if bucket not in buckets:
        client.create_bucket(Bucket=bucket)


def store_report_artifacts(report_id: str, title: str, markdown: str, html: str) -> str | None:
    """Persist the canonical Markdown, HTML and PDF variants in report storage."""
    try:
        settings = get_settings()
        client = _s3_client()
        _ensure_bucket(client, settings.minio_bucket_reports)
        prefix = f"reports/{report_id}"
        artifacts = (
            ("report.md", markdown.encode("utf-8"), "text/markdown; charset=utf-8"),
            ("report.html", html.encode("utf-8"), "text/html; charset=utf-8"),
            ("report.pdf", render_report_pdf(title, markdown), "application/pdf"),
        )
        for filename, body, content_type in artifacts:
            client.put_object(Bucket=settings.minio_bucket_reports, Key=f"{prefix}/{filename}", Body=body, ContentType=content_type)
        return prefix
    except Exception:
        logger.exception("Failed to persist report artifacts for report_id=%s", report_id)
        return None


def store_audit_artifacts(report_id: str, audit_markdown: str, audit_payload: dict) -> bool:
    """Persist the non-secret run audit as Markdown, JSON and a printable PDF."""
    try:
        settings = get_settings()
        client = _s3_client()
        _ensure_bucket(client, settings.minio_bucket_reports)
        prefix = f"reports/{report_id}"
        client.put_object(Bucket=settings.minio_bucket_reports, Key=f"{prefix}/audit.md", Body=(audit_markdown or "").encode("utf-8"), ContentType="text/markdown; charset=utf-8")
        client.put_object(Bucket=settings.minio_bucket_reports, Key=f"{prefix}/audit.json", Body=json.dumps(audit_payload or {}, ensure_ascii=False, indent=2, default=str).encode("utf-8"), ContentType="application/json; charset=utf-8")
        client.put_object(Bucket=settings.minio_bucket_reports, Key=f"{prefix}/audit.pdf", Body=render_report_pdf("MindVision 运行说明与审计记录", audit_markdown or ""), ContentType="application/pdf")
        return True
    except Exception:
        logger.exception("Failed to persist audit artifacts for report_id=%s", report_id)
        return False

