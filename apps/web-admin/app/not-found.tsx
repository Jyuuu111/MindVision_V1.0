import Link from "next/link";
import { AssetEmpty } from "../components/AssetPage";

export default function UnavailablePage() {
  return <section className="asset-surface mv-not-found" aria-label="页面暂不可用">
    <AssetEmpty icon="material" title="页面暂不可用">
      <div>请通过主导航打开所需的工作区。</div>
      <div className="asset-actions"><Link className="asset-button primary" href="/">返回工作台</Link></div>
    </AssetEmpty>
  </section>;
}
