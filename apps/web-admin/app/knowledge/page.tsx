"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { AssetEmpty, AssetHeader, AssetStatus } from "../../components/AssetPage";
import {
  approveKnowledgeCandidate,
  createKnowledgeBase,
  createKnowledgeCandidatesFromReport,
  deleteKnowledgeDocument,
  getKnowledgeBases,
  getKnowledgeDocuments,
  ingestKnowledgeCandidate,
  uploadKnowledgeDocument,
} from "../../lib/api";

type KnowledgeBase = {
  id: string;
  slug: string;
  name: string;
  domain: string;
  description: string;
  qdrant_collection: string;
  enabled: boolean;
  document_count: number;
};

type KnowledgeDocument = {
  id: string;
  title: string;
  filename: string;
  content_type: string;
  text_preview: string;
  vector_status: string;
  storage_key?: string;
  created_at: string;
  status?: string;
  source_type?: string;
  extra_metadata?: Record<string, any>;
};

const domainLabels: Record<string, string> = {
  opinion: "舆情分析",
  verification: "真假研判",
  support: "通用支撑",
  general: "通用",
};

export default function KnowledgePage() {
  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [documents, setDocuments] = useState<KnowledgeDocument[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const fileControl = useRef<HTMLInputElement>(null);
  const [title, setTitle] = useState("");
  const [reportId, setReportId] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);
  const [ready, setReady] = useState(false);
  const [newBase, setNewBase] = useState({ slug: "", name: "", domain: "general", description: "" });

  const selected = useMemo(() => bases.find((item) => item.id === selectedId) || bases[0], [bases, selectedId]);

  async function loadBases() {
    const result = await getKnowledgeBases();
    setBases(result.items || []);
    setReady(true);
    if (!selectedId && result.items?.[0]?.id) setSelectedId(result.items[0].id);
  }

  async function loadDocuments(baseId: string) {
    if (!baseId) return;
    const result = await getKnowledgeDocuments(baseId);
    setDocuments(result.items || []);
  }

  useEffect(() => { loadBases(); }, []);
  useEffect(() => { if (selected?.id) loadDocuments(selected.id); }, [selected?.id]);

  async function submitUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected?.id || !file) {
      setMessage("请先选择知识库和要上传的文件。");
      return;
    }
    setLoading(true);
    setMessage("正在上传文档…");
    try {
      await uploadKnowledgeDocument(selected.id, file, title.trim() || undefined);
      setFile(null);
      if (fileControl.current) fileControl.current.value = "";
      setTitle("");
      setMessage("文档已上传。可在文档列表查看索引状态。");
      await loadBases();
      await loadDocuments(selected.id);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "上传失败");
    } finally { setLoading(false); }
  }

  async function submitCandidates(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected?.id || !reportId.trim()) {
      setMessage("请先选择知识库并填写报告 ID。候选只会保存来源元数据，需审核后入库。");
      return;
    }
    setLoading(true);
    setMessage("正在从报告审计记录提取来源候选，不会自动写入向量库。");
    try {
      const result = await createKnowledgeCandidatesFromReport(reportId.trim(), selected.id);
      setMessage(`已生成 ${result.created || 0} 条待审核候选。请逐条审核后再入库。`);
      setReportId("");
      await loadBases();
      await loadDocuments(selected.id);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "生成候选失败");
    } finally { setLoading(false); }
  }

  async function submitNewBase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!newBase.slug.trim() || !newBase.name.trim()) {
      setMessage("请填写知识库标识和名称。");
      return;
    }
    setLoading(true);
    try {
      const created = await createKnowledgeBase(newBase);
      setNewBase({ slug: "", name: "", domain: "general", description: "" });
      setSelectedId(created.id);
      setMessage("知识库已创建。");
      await loadBases();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "创建失败");
    } finally { setLoading(false); }
  }

  async function removeDocument(documentId: string) {
    setLoading(true);
    try {
      await deleteKnowledgeDocument(documentId);
      setMessage("文档记录已删除。");
      if (selected?.id) await loadDocuments(selected.id);
      await loadBases();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "删除失败");
    } finally { setLoading(false); }
  }

  async function reviewCandidate(documentId: string, action: "approve" | "ingest") {
    setLoading(true);
    try {
      if (action === "approve") {
        await approveKnowledgeCandidate(documentId);
        setMessage("候选已批准，可继续入库。");
      } else {
        await ingestKnowledgeCandidate(documentId);
        setMessage("候选已入库并尝试同步向量库。");
      }
      if (selected?.id) await loadDocuments(selected.id);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "候选操作失败");
    } finally { setLoading(false); }
  }

  return (
    <div className="asset-page mv-knowledge">
      <AssetHeader title="知识库"/>

      <section className="knowledge-layout">
        <div className="asset-panel knowledge-sidebar">
          <div className="panel-title"><h2>知识库列表</h2><span>{bases.length} 个</span></div>
          <div className="kb-list">
            {bases.map((base) => <button aria-pressed={selected?.id === base.id} className={selected?.id === base.id ? "active" : ""} disabled={loading} key={base.id} type="button" onClick={() => setSelectedId(base.id)}><strong>{base.name}</strong><small>{domainLabels[base.domain] || base.domain} · {base.document_count} 份文档</small></button>)}
          </div>
          <details className="asset-disclosure"><summary>新增知识库</summary>
          <form className="kb-create-form" onSubmit={submitNewBase}>
            <input placeholder="标识，例如 emergency_policy" value={newBase.slug} onChange={(event) => setNewBase((value) => ({ ...value, slug: event.target.value }))} />
            <input placeholder="知识库名称" value={newBase.name} onChange={(event) => setNewBase((value) => ({ ...value, name: event.target.value }))} />
            <select value={newBase.domain} onChange={(event) => setNewBase((value) => ({ ...value, domain: event.target.value }))}><option value="general">通用</option><option value="opinion">舆情分析</option><option value="verification">真假研判</option><option value="support">通用支撑</option></select>
            <textarea placeholder="说明这个知识库的用途" value={newBase.description} onChange={(event) => setNewBase((value) => ({ ...value, description: event.target.value }))} />
            <button disabled={loading} type="submit">创建知识库</button>
          </form>
          </details>
        </div>

        <div className="knowledge-main">
          {selected ? <>
            <section className="asset-panel kb-detail-card"><div><h2>{selected.name}</h2><p>{selected.description}</p></div><span className="asset-status" data-state={selected.enabled ? "indexed" : "pending"}>{selected.enabled ? "已启用" : "已停用"}</span></section>
            <div className="mv-knowledge-actions">
            <form className="asset-panel kb-upload-card" onSubmit={submitUpload}>
              <div><h2>上传知识文件</h2><p>支持 TXT、Markdown、CSV、JSON、YAML、PDF。</p></div>
              <input aria-label="文档标题" placeholder="文档标题（可选）" value={title} onChange={(event) => setTitle(event.target.value)} />
              <input ref={fileControl} aria-label="选择知识文件" accept=".txt,.md,.csv,.json,.yaml,.yml,.pdf,text/*,application/pdf" type="file" onChange={(event) => setFile(event.target.files?.[0] || null)} />
              <button disabled={loading || !file} type="submit">上传并索引</button>
            </form>

            <form className="asset-panel kb-upload-card" onSubmit={submitCandidates}>
              <div><h2>从报告提取来源</h2><p>提取报告关联的来源，审核通过后可入库。</p></div>
              <input aria-label="报告 ID" placeholder="输入报告 ID" value={reportId} onChange={(event) => setReportId(event.target.value)} />
              <button disabled={loading || !reportId.trim()} type="submit">提取待审核候选</button>
            </form>
            </div>

            <section className="asset-panel kb-documents"><div className="panel-title"><h2>文档列表</h2><span>{documents.length} 份</span></div>
              {documents.length ? <div className="kb-doc-table">{documents.map((doc) => <article key={doc.id}>
                <div><strong>{doc.title}</strong><span>{doc.filename}</span><p>{doc.text_preview || "暂无预览文本"}</p></div>
                <div className="kb-doc-meta">
                  <AssetStatus state={doc.source_type === "report_candidate" ? (doc.extra_metadata?.candidate_status || doc.status || "pending_review") : doc.vector_status}/>
                  {doc.source_type === "report_candidate" && doc.extra_metadata?.candidate_status === "pending_review" ? <button disabled={loading} type="button" onClick={() => reviewCandidate(doc.id, "approve")}>批准</button> : null}
                  {doc.source_type === "report_candidate" && doc.extra_metadata?.candidate_status === "approved" ? <button disabled={loading} type="button" onClick={() => reviewCandidate(doc.id, "ingest")}>入库</button> : null}
                  <button disabled={loading} type="button" onClick={() => removeDocument(doc.id)}>删除</button>
                </div>
              </article>)}</div> : <div className="empty-state">当前知识库还没有上传文档。</div>}
            </section>
          </> : <div className="asset-surface"><AssetEmpty icon="knowledge" title={ready ? "暂无知识库" : "正在读取知识库…"}>{ready && "可从左侧创建知识库。"}</AssetEmpty></div>}
          {message && <p className="asset-feedback" role="status">{message}</p>}
        </div>
      </section>
    </div>
  );
}
