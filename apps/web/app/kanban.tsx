"use client";

import { useEffect, useRef, useState } from "react";

export type Task = {
  parent_id: string | null; tag_ids: string[];
  project_id: string | null; estimate_minutes: number | null; ready: boolean;
  child_progress: { total: number; completed: number };
  id: string; title: string; description: string; status_key: string; priority_key: string;
  completed_at: string | null; due_date: string | null; archived_at: string | null; etag: string;
};
type Option = { key: string; label: string; color: string };
export type Settings = { statuses: (Option & { completed: boolean })[]; priorities: Option[] };

type Props = {
  tasks: Task[];
  settings: Settings;
  writable: boolean;
  saving: boolean;
  onMove: (task: Task, status: string) => Promise<boolean>;
  projectNames?: Map<string, string>;
};

export function Kanban({ tasks, settings, writable, saving, onMove, projectNames }: Props) {
  const [dragged, setDragged] = useState<Task | null>(null);
  const [target, setTarget] = useState<string | null>(null);
  const board = useRef<HTMLDivElement>(null);
  const [focus, setFocus] = useState<string | null>(null);

  useEffect(() => {
    if (!focus || saving) return;
    const card = board.current?.querySelector<HTMLSelectElement>(`[data-task-id="${CSS.escape(focus)}"] select`);
    (card ?? board.current)?.focus();
    setFocus(null);
  }, [focus, saving]);

  const groups = new Map(settings.statuses.map(status => [status.key, [] as Task[]]));
  const unknown = [];
  for (const task of tasks) {
    const group = groups.get(task.status_key);
    if (group) group.push(task);
    else unknown.push(task);
  }
  const columns: Option[] = [...settings.statuses];
  if (unknown.length) {
    columns.push({ key: "", label: "未定義の状態", color: "#926000" });
    groups.set("", unknown);
  }

  function stopDrag() {
    setDragged(null);
    setTarget(null);
  }

  async function move(task: Task, key: string) {
    if (!writable || saving || !key || key === task.status_key) return;
    if (await onMove(task, key)) setFocus(task.id);
  }

  return <div ref={board} className="kanban" role="region" aria-label="カンバンボード" tabIndex={0}>
    {columns.map(column => {
      const cards = groups.get(column.key) ?? [];
      const canDrop = dragged && column.key && column.key !== dragged.status_key && writable && !saving;
      return <section key={column.key} aria-label={column.label}
        className={`kanban-column${canDrop && target === column.key ? " drop-target" : ""}`}
        onDragOver={event => {
          if (!canDrop) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = "move";
          setTarget(column.key);
        }}
        onDragLeave={event => {
          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setTarget(null);
        }}
        onDrop={event => {
          event.preventDefault();
          if (canDrop) void move(dragged, column.key);
          stopDrag();
        }}>
        <h2><span className="status-dot" style={{ backgroundColor: column.color }} />
          {column.label}<span className="column-count">{cards.length}</span></h2>
        {!cards.length && <p className="empty-column">{canDrop ? "ここに移動" : "タスクなし"}</p>}
        <ul>
          {cards.map(task => {
            const priority = settings.priorities.find(item => item.key === task.priority_key);
            return <li key={task.id} data-task-id={task.id}
              className={`task-card${dragged?.id === task.id ? " dragging" : ""}`}
              draggable={writable && !saving}
              onDragStart={event => {
                if (!writable || saving || (event.target as HTMLElement).closest("select")) {
                  event.preventDefault();
                  return;
                }
                event.dataTransfer.effectAllowed = "move";
                event.dataTransfer.setData("text/plain", "task");
                setDragged(task);
              }}
              onDragEnd={stopDrag}>
              <div className="card-meta">
                <span><span className="status-dot" style={{ backgroundColor: priority?.color ?? "#64748b" }} />
                  優先度 {priority?.label ?? task.priority_key}</span>
                {task.due_date && <time dateTime={task.due_date}>期限 {task.due_date}</time>}
              </div>
              {task.project_id && projectNames &&
                <span className="summary-project">{projectNames.get(task.project_id) ?? "名称不明のプロジェクト"}</span>}
              <h3>{task.title}</h3>
              {task.description && <p>{task.description}</p>}
              {writable && <select value={task.status_key} disabled={saving}
                aria-label={`${task.title} の状態`} onChange={event => void move(task, event.target.value)}>
                {!column.key && <option disabled value={task.status_key}>{task.status_key}</option>}
                {settings.statuses.map(status => <option key={status.key} value={status.key}>{status.label}</option>)}
              </select>}
            </li>;
          })}
        </ul>
      </section>;
    })}
  </div>;
}
