"use client";

import { useEffect, useState } from "react";
import { type Settings, type Task } from "./kanban";
import { type Credential, request } from "./request";

const filters = {
  open: "未完了",
  overdue: "期限超過",
  today: "今日が期限",
  in_progress: "進行中",
} as const;
type Group = keyof typeof filters;
type OpenTask = Pick<Task, "id" | "title" | "status_key" | "priority_key" | "due_date"> & {
  groups: Group[]; project_id?: string | null; project_name?: string | null;
};
type Summary = {
  today: string; timezone: string; total: number; completed: number;
  overdue: number; due_today: number; in_progress: number;
  status_counts: Record<string, number>; settings: Settings; open_tasks: OpenTask[];
};
type Props = {
  base: string;
  token: () => Promise<Credential>;
  writable: boolean;
  saving: boolean;
  revision: number;
  onComplete: (task: Task) => Promise<void>;
  onRefresh: () => void;
};

const pageSize = 8;
const formatDate = (date: string) => date.replaceAll("-", "/");
const explain = (err: unknown) => err instanceof Error ? err.message : "データを取得できませんでした。";

function Details({ preview, base, token, saving, writable, onComplete, onRefresh }:
  Omit<Props, "revision"> & { preview: OpenTask }) {
  const { id } = preview;
  const [task, setTask] = useState<Task>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    token().then(auth => request<Task>(auth, `${base}/tasks/${id}`, { signal: controller.signal }))
      .then(result => { if (!controller.signal.aborted) setTask(result); })
      .catch(err => { if (!controller.signal.aborted) setError(explain(err)); });
    return () => controller.abort();
  }, [base, id, token]);
  if (error || (task && (task.archived_at || task.completed_at || task.title !== preview.title ||
      task.due_date !== preview.due_date || task.priority_key !== preview.priority_key || task.status_key !== preview.status_key))) {
    return <p role="alert">{error || "タスクが変更されました。最新の内容を確認してください。"}{" "}
      <button className="secondary" onClick={onRefresh}>再読み込み</button></p>;
  }
  if (!task) return <p role="status">詳細を取得中…</p>;
  return <div className="summary-detail">
    <p>{task.description || "説明はありません。"}</p>
    {writable && <button disabled={saving} onClick={() => onComplete(task)}>完了にする</button>}
  </div>;
}

export function Dashboard(props: Props) {
  const { base, token, revision, onRefresh, saving } = props;
  const [summary, setSummary] = useState<Summary>();
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<Group>("open");
  const [page, setPage] = useState(0);
  const [expanded, setExpanded] = useState<string>();
  useEffect(() => {
    const controller = new AbortController();
    setSummary(undefined);
    setError("");
    setExpanded(undefined);
    token().then(auth => request<Summary>(auth, `${base}/dashboard`, { signal: controller.signal }))
      .then(result => { if (!controller.signal.aborted) setSummary(result); })
      .catch(err => { if (!controller.signal.aborted) setError(explain(err)); });
    return () => controller.abort();
  }, [base, token, revision]);

  if (error) return <div className="notice error" role="alert">{error}{" "}
    <button className="secondary" onClick={onRefresh}>再読み込み</button></div>;
  if (!summary) return <p role="status">タスクを集計中…</p>;

  const { settings, status_counts, total, completed, open_tasks } = summary;
  const counts = {
    open: open_tasks.length, overdue: summary.overdue, today: summary.due_today, in_progress: summary.in_progress,
  };
  const percent = total ? Math.round(completed / total * 100) : 0;
  const matched = filter === "open" ? open_tasks : open_tasks.filter(task => task.groups.includes(filter));
  const pages = Math.ceil(matched.length / pageSize);
  const currentPage = Math.min(page, Math.max(0, pages - 1));
  const entries = matched.slice(currentPage * pageSize, (currentPage + 1) * pageSize);
  const statuses = new Map(settings.statuses.map(item => [item.key, item]));
  const priorities = new Map(settings.priorities.map(item => [item.key, item]));
  const unknown = Object.entries(status_counts).filter(([key]) => !statuses.has(key))
    .reduce((sum, [, count]) => sum + count, 0);

  function select(group: Group, index = 0) {
    setExpanded(undefined);
    setFilter(group);
    setPage(index);
  }

  return <div className="dashboard">
    <div className="summary-bar">
      <p><time dateTime={summary.today}>{formatDate(summary.today)}</time> · {summary.timezone}</p>
      <button className="secondary" disabled={saving} onClick={onRefresh}>再読み込み</button>
    </div>
    <div role="group" aria-label="タスクの絞り込み" className="summary-filters">
      {(Object.keys(filters) as Group[]).map(key =>
        <button key={key} className={`metric metric-${key}`} disabled={saving}
          aria-pressed={filter === key} onClick={() => select(key)}>
          <span>{filters[key]}</span>
          <strong>{counts[key]}<small>件</small></strong>
        </button>)}
    </div>
    <div className="workspace-layout">
      <section className="panel summary-list" aria-label="対象タスク">
        <div className="summary-bar"><h2>{filters[filter]}のタスク</h2><span>期限が近い順</span></div>
        {!entries.length && <p>{!total ? "タスクはまだありません。一覧から作成できます。" :
          !open_tasks.length ? "すべてのタスクが完了しました。" : "該当するタスクはありません。"}</p>}
        <ul>{entries.map(task => {
          const status = statuses.get(task.status_key);
          const priority = priorities.get(task.priority_key);
          const open = expanded === task.id;
          return <li key={task.id}>
            <button className="summary-task" aria-expanded={open} disabled={saving}
              onClick={() => setExpanded(open ? undefined : task.id)}>
              <span className="summary-task-name">
                <span className={task.project_id ? "summary-project" : "summary-project none"}>
                  {task.project_id ? task.project_name || "名称不明のプロジェクト" : "プロジェクト未所属"}</span>
                <strong>{task.title}</strong>
                <span className="summary-meta">
                  <span className="status-dot" style={{ backgroundColor: status?.color ?? "#64748b" }} />
                  {status?.label ?? task.status_key} · 優先度 {priority?.label ?? task.priority_key}
                </span>
              </span>
              {task.due_date ?
                <time dateTime={task.due_date} className={task.groups.includes("overdue") ? "late" : ""}>
                  {task.groups.includes("today") ? "今日" : formatDate(task.due_date)}
                </time> : <span>期限なし</span>}
              <span className="disclosure" aria-hidden="true">⌄</span>
            </button>
            {open && <Details {...props} preview={task} />}
          </li>;
        })}</ul>
        {pages > 1 && <div className="actions">
          <button className="secondary" disabled={saving || !currentPage}
            onClick={() => select(filter, currentPage - 1)}>前へ</button>
          <span>{currentPage + 1} / {pages}</span>
          <button className="secondary" disabled={saving || currentPage + 1 >= pages}
            onClick={() => select(filter, currentPage + 1)}>次へ</button>
        </div>}
      </section>
      <section className="panel summary-progress" aria-label="全体の進捗">
        <h2>全体の進捗</h2>
        <div className="progress-ring" style={{ background: `conic-gradient(#204fbe ${percent}%, #e8eef8 0)` }}>
          <div><strong>{total ? `${percent}%` : "—"}</strong><span>完了率</span></div>
        </div>
        <p>{total}件中 {completed}件完了</p>
        <dl>
          {settings.statuses.map(status => <div key={status.key}>
            <dt><span className="status-dot" style={{ backgroundColor: status.color }} />{status.label}</dt>
            <dd>{Object.hasOwn(status_counts, status.key) ? status_counts[status.key] : 0}件</dd>
          </div>)}
          {unknown > 0 && <div><dt>未定義の状態</dt><dd>{unknown}件</dd></div>}
        </dl>
      </section>
    </div>
  </div>;
}
