export function formatBeijingTime(value?: string) {
  if (!value) return "—";
  const date = new Date(/Z$|[+-]\d{2}:?\d{2}$/i.test(value) ? value : value + "Z");
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}

export type UiMetric = {
  title: string;
  value: string | number;
  unit?: string;
  trend?: string;
  tone?: string;
};

export type UiHero = {
  title: string;
  description: string;
  primary_action?: string;
  primary_action_url?: string;
  secondary_action?: string;
  secondary_action_url?: string;
  tone?: string;
  stats?: Array<{ label: string; value: string | number }>;
};

export type UiChart = {
  title: string;
  kind: "line" | "bars" | "donut" | "flow" | "table" | "pie" | "horizontal_bars";
  series?: Array<{ label: string; value: string | number } | string | number>;
  href?: string;
};

export type UiTable = {
  title: string;
  columns: string[];
  rows: Array<Record<string, any>>;
  detail_href?: string;
};

export type UiAlertItem = {
  title: string;
  level: string;
  text: string;
  time: string;
  type?: string;
  href?: string;
};

export type UiPriorityTask = {
  title: string;
  priority: string;
  summary: string;
  wait_time: string;
  href?: string;
};

export type UiReportProgress = {
  title: string;
  type: string;
  progress: string;
  estimated_time: string;
  status: string;
  href?: string;
};

export type UiRightPanel = {
  todo?: Array<{ title: string; count: number }>;
  activities?: Array<{ agent: string; text: string; status: string; time: string }>;
  alerts?: Array<UiAlertItem>;
  reports?: Array<{ id?: string; title: string; time: string }>;
  alert_panel?: {
    total: number;
    view_all_href?: string;
    items: UiAlertItem[];
  };
  priority_queue?: UiPriorityTask[];
  rank_items?: Array<{ label: string; value: string | number }>;
  report_progress_panel?: {
    in_progress: number;
    pending: number;
    failed: number;
    items: UiReportProgress[];
  };
};

export type UiBottomPanel = {
  mode: string;
  title?: string;
  left?: {
    title: string;
    chart?: UiChart;
    description?: string;
  };
  right?: {
    title: string;
    chart?: UiChart;
    description?: string;
    items?: Array<{ label: string; value: string | number }>;
  };
  agent_stats?: {
    trend_chart?: UiChart;
    top_success?: Array<{ name: string; value: string }>;
    top_error?: Array<{ name: string; value: string }>;
  };
};

export type UiAgent = {
  name: string;
  status: string;
  reason?: string;
  domain?: string;
  input?: string;
  capability?: string;
  tools?: string;
  tasks?: number;
  success?: string;
};

export type UiTabContent = {
  label: string;
  charts?: UiChart[];
  table?: UiTable;
  description?: string;
};

export type UiPagePayload = {
  slug: string;
  title: string;
  subtitle?: string;
  updated_at?: string;
  placeholder?: boolean;
  tabs?: string[];
  tab_contents?: UiTabContent[];
  metrics?: UiMetric[];
  hero?: UiHero;
  charts?: UiChart[];
  table?: UiTable;
  right?: UiRightPanel;
  agents?: UiAgent[];
  sidebar_mode?: "default" | "risk_alerts" | "priority_queue" | "agent_alerts" | "task_alerts" | "datasource_alerts" | "report_progress";
  bottom_mode?: "agent_strip" | "topic_distribution" | "dimension_scores" | "agent_stats" | "task_efficiency" | "data_quality" | "report_efficiency";
  bottom_panel?: UiBottomPanel;
  judgment_rules?: string;
  global_action?: { label: string; href: string };
};
