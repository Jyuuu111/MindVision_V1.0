"use client";

import { useEffect, useMemo, useState } from "react";
import { getSystemSettings, saveSystemSettings, testProviderConnection } from "../../lib/api";
import { AssetHeader } from "../../components/AssetPage";

type FieldType = "text" | "secret" | "model" | "select" | "number" | "boolean";

type SettingField = {
  key: string;
  label: string;
  type: FieldType;
  options?: string[];
};

type SettingGroup = {
  id: string;
  title: string;
  description: string;
  fields: SettingField[];
};

type SettingValue = {
  value: string | number | boolean | null;
  configured: boolean | null;
};

const modelOptions = ["qwen-turbo", "qwen-plus", "qwen-max", "qwen3-max", "gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "deepseek-chat"];

const modelGroups: Record<string, string> = {
  QUERY_ENGINE: "检索分析",
  MEDIA_ENGINE: "媒体研判",
  INSIGHT_ENGINE: "态势洞察",
  REPORT_ENGINE: "舆情报告编写",
  FORUM_HOST: "舆情讨论主持",
  VERIFICATION_AGENT: "真假研判默认配置",
  FACT_CHECK_AGENT: "事实核查",
  CONTENT_RATIONALITY_AGENT: "内容合理性",
  SOURCE_CREDIBILITY_AGENT: "来源可信度",
  TAMPER_TRACE_AGENT: "篡改痕迹",
  AIGC_DETECTION_AGENT: "AIGC 检测",
  RISK_CONTENT_AGENT: "风险内容",
  PROPAGATION_RISK_AGENT: "传播风险",
  TASK_PLANNER_AGENT: "任务编排",
  EVIDENCE_MANAGER_AGENT: "证据管理",
  HOST_AGENT: "综合研判主持",
  REPORT_GENERATOR_AGENT: "综合报告生成",
};
const modelFields: Record<string, string> = {
  API_KEY: "访问密钥", BASE_URL: "服务地址", MODEL_NAME: "模型名称",
  TEMPERATURE: "生成随机性", MAX_TOKENS: "最大输出 Token", REQUEST_TIMEOUT: "请求超时（秒）",
};
const modelKeyPattern = /^(.+)_(API_KEY|BASE_URL|MODEL_NAME|TEMPERATURE|MAX_TOKENS|REQUEST_TIMEOUT)$/;
const sectionLabels: Record<string, string> = {
  search: "联网检索", crawler: "采集服务", agent_runtime: "协作与知识检索", local_models: "本地情感分析",
};

function organizeFields(group: SettingGroup) {
  if (!group.fields.some(field => field.key === "QUERY_ENGINE_API_KEY")) {
    return [{title: "", fields: group.fields}];
  }
  const sections = new Map<string, SettingField[]>();
  for (const field of group.fields) {
    const match = modelKeyPattern.exec(field.key);
    const title = match ? modelGroups[match[1]] : null;
    const section = title || "其他模型配置";
    const fields = sections.get(section) || [];
    fields.push(title && match ? {...field, label: modelFields[match[2]]} : field);
    sections.set(section, fields);
  }
  return Array.from(sections, ([title, fields]) => ({title, fields}));
}

function sectionName(group: SettingGroup) {
  return sectionLabels[group.id] || group.title.replace("LLM Agent 模型与 API", "智能体模型连接");
}

function fieldInputType(type: FieldType) {
  if (type === "secret") return "password";
  if (type === "number") return "number";
  return "text";
}

export function SettingsPanel() {
  const [groups, setGroups] = useState<SettingGroup[]>([]);
  const [values, setValues] = useState<Record<string, string | boolean>>({});
  const [configuredSecrets, setConfiguredSecrets] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    async function load() {
      setLoading(true);
      setError(null);
      try {
        const data = await getSystemSettings();
        setGroups(data.groups || []);

        const nextValues: Record<string, string | boolean> = {};
        const nextSecrets: Record<string, boolean> = {};
        Object.entries((data.values || {}) as Record<string, SettingValue>).forEach(([key, item]) => {
          if (typeof item.value === "boolean") {
            nextValues[key] = item.value;
          } else if (item.value === null || item.value === undefined) {
            nextValues[key] = "";
          } else {
            nextValues[key] = String(item.value);
          }
          if (item.configured !== null) nextSecrets[key] = Boolean(item.configured);
        });
        setValues(nextValues);
        setConfiguredSecrets(nextSecrets);
      } catch (err) {
        setError(err instanceof Error ? err.message : "读取系统设置失败");
      } finally {
        setLoading(false);
      }
    }

    load();
  }, []);

  const totalFields = useMemo(() => groups.reduce((count, group) => count + group.fields.length, 0), [groups]);

  function updateValue(key: string, value: string | boolean) {
    setValues((current) => ({ ...current, [key]: value }));
  }

  async function onSave() {
    setSaving(true);
    setMessage(null);
    setError(null);
    try {
      const result = await saveSystemSettings(values);
      const saved = result.saved || [];
      setMessage(saved.length ? `已保存 ${saved.length} 项配置。` : "没有新的配置需要保存。");
      const refreshed = result.settings;
      if (refreshed?.values) {
        const nextSecrets: Record<string, boolean> = {};
        const secretKeys: string[] = [];
        Object.entries(refreshed.values as Record<string, SettingValue>).forEach(([key, item]) => {
          if (item.configured !== null) {
            nextSecrets[key] = Boolean(item.configured);
            secretKeys.push(key);
          }
        });
        setConfiguredSecrets(nextSecrets);
        setValues((current) => {
          const next = { ...current };
          secretKeys.forEach((key) => {
            next[key] = "";
          });
          return next;
        });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存系统设置失败");
    } finally {
      setSaving(false);
    }
  }

  async function onTest() {
    setTesting(true);
    setMessage(null);
    setError(null);
    try {
      const result = await testProviderConnection();
      if (result.status === "ok") {
        setMessage(`连接成功，模型 ${result.model}，耗时 ${result.latency_ms} ms。`);
      } else {
        setError("模型连接失败：" + (result.error || result.status));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "模型连接失败。");
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className="asset-page mv-settings">
      <AssetHeader title="系统设置">
          <button className="asset-button" onClick={onTest} disabled={loading || saving || testing}>
            {testing ? "测试中…" : "测试模型连接"}
          </button>
          <button className="asset-button primary" onClick={onSave} disabled={loading || saving || testing || totalFields === 0}>
            {saving ? "保存中" : "保存配置"}
          </button>
      </AssetHeader>

      {message && <p className="asset-feedback" role="status">{message}</p>}
      {error && <p className="asset-feedback error" role="alert">{error}</p>}

      {loading ? (
        <div className="asset-panel" role="status">正在读取系统设置…</div>
      ) : (
        <div className="mv-settings-layout">
          {groups.length > 0 && <nav className="mv-settings-index asset-panel" aria-label="设置目录">
            {groups.map(group => <a key={group.id} href={`#settings-${group.id}`}>{sectionName(group)}</a>)}
          </nav>}
          <div className="asset-stack">
          <datalist id="model-options">
            {modelOptions.map((option) => (
              <option key={option} value={option} />
            ))}
          </datalist>
          {groups.map((group) => (
            <section className="asset-panel mv-settings-section" id={`settings-${group.id}`} key={group.id}>
              <div className="settings-section__head">
                <h2>{sectionName(group)}</h2>
                <p>{group.description}</p>
              </div>
              {organizeFields(group).map(section => <div className={section.title ? "mv-model-group" : undefined} key={section.title}>
                {section.title && <h3>{section.title}</h3>}
                <div className="settings-form">
                {section.fields.map((field) => {
                  const value = values[field.key];
                  const options = field.options || [];

                  return (
                    <label className={field.type === "boolean" ? "asset-field mv-setting-toggle" : "asset-field"} key={field.key} title={field.key}>
                      <span>{field.label}</span>
                      {field.type === "select" ? (
                        <select
                          value={String(value ?? "")}
                          onChange={(event) => updateValue(field.key, event.target.value)}
                        >
                          {options.map((option) => (
                            <option key={option} value={option}>
                              {option}
                            </option>
                          ))}
                        </select>
                      ) : field.type === "model" ? (
                        <input
                          list="model-options"
                          type="text"
                          value={String(value ?? "")}
                          placeholder="输入或选择模型名"
                          onChange={(event) => updateValue(field.key, event.target.value)}
                        />
                      ) : field.type === "boolean" ? (
                        <span className="switch-row">
                          <input
                            checked={Boolean(value)}
                            type="checkbox"
                            onChange={(event) => updateValue(field.key, event.target.checked)}
                          />
                          <span>{value ? "已启用" : "未启用"}</span>
                        </span>
                      ) : (
                        <input
                          type={fieldInputType(field.type)}
                          value={String(value ?? "")}
                          placeholder={
                            field.type === "secret" && configuredSecrets[field.key]
                              ? "已配置，留空表示不修改"
                              : "请输入配置值"
                          }
                          onChange={(event) => updateValue(field.key, event.target.value)}
                        />
                      )}
                    </label>
                  );
                })}
                </div>
              </div>)}
            </section>
          ))}
          </div>
        </div>
      )}
    </div>
  );
}



