import { notFound } from "next/navigation";
import { AssetHeader } from "../../components/AssetPage";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
export default function AnnotationWorkbenchPage() {
  if (process.env.NEXT_PUBLIC_ENABLE_ANNOTATIONS === "false") notFound();
  return <section className="asset-page"><AssetHeader title="人工标注"/><iframe className="asset-annotation-frame" title="人工标注工作台" src={API_BASE + "/annotations/workbench"}/></section>;
}
