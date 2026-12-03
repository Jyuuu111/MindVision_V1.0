from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[3]
REPORT_APP = ROOT / "services" / "report-service" / "app"
if str(REPORT_APP) not in sys.path:
    sys.path.insert(0, str(REPORT_APP))


class ExportAdapter:
    """BettaFish export facade for HTML, Markdown, PDF, and ReportEngine IR."""

    def __init__(self) -> None:
        self.base = Path(__file__).resolve().parent
        self.generated_dir = self.base / "generated"
        self.generated_dir.mkdir(parents=True, exist_ok=True)

    def examples(self) -> dict:
        files = []
        for pattern in ("final_reports/*", "generated/*"):
            files.extend(str(path.relative_to(self.base)) for path in self.base.glob(pattern) if path.is_file())
        return {
            "source_path": "services/export-service/app",
            "examples": files,
            "export_modes": ["html", "markdown", "pdf", "report-engine-ir-pdf"],
            "pdf_dependency": self.pdf_dependency_status(),
            "mvp_mode": "real-export-adapter",
        }

    def pdf_dependency_status(self) -> dict:
        try:
            from ReportEngine.utils.dependency_check import check_pango_available

            available, message = check_pango_available()
            return {
                "status": "ok" if available else "dependency_missing",
                "available": bool(available),
                "renderer": "WeasyPrint/Pango",
                "message": message,
            }
        except Exception as exc:
            return {
                "status": "dependency_or_runtime_error",
                "available": False,
                "renderer": "WeasyPrint/Pango",
                "message": str(exc),
            }

    def export_plan(self, report_id: str, target_format: str) -> dict:
        return {
            "report_id": report_id,
            "target_format": target_format,
            "status": "ready",
            "supported_targets": ["html", "markdown", "pdf"],
            "pdf_dependency": self.pdf_dependency_status(),
            "source_scripts": [
                "services/export-service/app/export_pdf.py",
                "services/report-service/app/report_engine/renderers/pdf_renderer.py",
                "services/orchestrator-service/app/regenerate_latest_html.py",
                "services/orchestrator-service/app/regenerate_latest_md.py",
                "services/orchestrator-service/app/regenerate_latest_pdf.py",
            ],
        }

    def export_report(self, report: Any, target_format: str = "pdf") -> dict:
        target = (target_format or "pdf").lower()
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        stem = self._safe_filename(f"{getattr(report, 'id', 'report')}_{timestamp}")
        if target in {"md", "markdown"}:
            path = self.generated_dir / f"{stem}.md"
            path.write_text(getattr(report, "markdown", "") or "", encoding="utf-8")
            return self._result(report, "markdown", path)
        if target == "html":
            path = self.generated_dir / f"{stem}.html"
            path.write_text(getattr(report, "html", "") or "", encoding="utf-8")
            return self._result(report, "html", path)
        if target == "pdf":
            return self._export_html_to_pdf(report, self.generated_dir / f"{stem}.pdf")
        raise ValueError(f"Unsupported export format: {target_format}")

    def export_ir(self, document_ir: dict[str, Any], target_format: str = "pdf") -> dict:
        target = (target_format or "pdf").lower()
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        topic = (document_ir.get("metadata") or {}).get("topic") or (document_ir.get("metadata") or {}).get("title") or "ir"
        stem = self._safe_filename(f"{topic}_{timestamp}")
        if target == "json":
            path = self.generated_dir / f"{stem}.json"
            path.write_text(json.dumps(document_ir, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"status": "ok", "target_format": "json", "output_path": str(path)}
        if target in {"md", "markdown"}:
            from ReportEngine.renderers import MarkdownRenderer

            content = MarkdownRenderer().render(document_ir)
            path = self.generated_dir / f"{stem}.md"
            path.write_text(content, encoding="utf-8")
            return {"status": "ok", "target_format": "markdown", "output_path": str(path)}
        if target == "html":
            from ReportEngine.renderers import HTMLRenderer

            content = HTMLRenderer().render(document_ir)
            path = self.generated_dir / f"{stem}.html"
            path.write_text(content, encoding="utf-8")
            return {"status": "ok", "target_format": "html", "output_path": str(path)}
        if target == "pdf":
            from ReportEngine.renderers import PDFRenderer

            path = self.generated_dir / f"{stem}.pdf"
            PDFRenderer().render_to_pdf(document_ir, path)
            return {"status": "ok", "target_format": "pdf", "output_path": str(path)}
        raise ValueError(f"Unsupported export format: {target_format}")

    def _export_html_to_pdf(self, report: Any, output_path: Path) -> dict:
        html_content = getattr(report, "html", "") or self._markdown_as_html(getattr(report, "markdown", ""))
        try:
            from weasyprint import HTML

            HTML(string=html_content, base_url=str(self.base)).write_pdf(output_path)
            return self._result(report, "pdf", output_path)
        except Exception as exc:
            return {
                "status": "dependency_or_render_error",
                "target_format": "pdf",
                "report_id": getattr(report, "id", None),
                "error": str(exc),
                "pdf_dependency": self.pdf_dependency_status(),
            }

    @staticmethod
    def _markdown_as_html(markdown: str) -> str:
        escaped = (markdown or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f"<!doctype html><html lang=\"zh-CN\"><meta charset=\"utf-8\"><body><pre>{escaped}</pre></body></html>"

    @staticmethod
    def _safe_filename(value: str) -> str:
        cleaned = re.sub(r"[^0-9A-Za-z._-]+", "_", value).strip("._")
        return cleaned[:120] or "report"

    @staticmethod
    def _result(report: Any, target_format: str, path: Path) -> dict:
        return {
            "status": "ok",
            "target_format": target_format,
            "report_id": getattr(report, "id", None),
            "output_path": str(path),
            "size_bytes": path.stat().st_size if path.exists() else 0,
        }
