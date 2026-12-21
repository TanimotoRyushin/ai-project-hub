"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { CsvImport, Reports, TimeEntry } from "./work";
import { ProjectDetails, type Project } from "./project-details";
import { ProjectKnowledge } from "./project-knowledge";
import { RecurringTasks, TimeSummary } from "./automation";
import { DataRepair } from "./repair";
import { TaskOptions } from "./task-options";
import { Dashboard } from "./dashboard";
import { type Credential, envelope, request } from "./request";

import { Kanban, type Settings, type Task } from "./kanban";

type Field = {
  id: string; name: string; type: "Text" | "Number" | "Date" | "URL" | "Select" | "MultiSelect" | "Checkbox";
  required: boolean; options: { key: string; label: string }[];
};
type Props = { userId: string; workspace: { id: string; name: string; timezone: string; role: string }; token: () => Promise<Credential> };
type View = "dashboard" | "list" | "board";

// The kanban keeps a "done" column, so its open-task view still shows recently completed cards.
const RECENT_DONE_DAYS = 14;

function shown(task: { completed_at?: string | null }, completion: string, board: boolean) {
  if (!completion) return true;
  if (board && completion === "false")
    return !task.completed_at || Date.now() - Date.parse(task.completed_at) <= RECENT_DONE_DAYS * 86_400_000;
  return String(!!task.completed_at) === completion;
}
const statusLabels: Record<string, string> = { todo: "未着手", in_progress: "進行中", done: "完了" };
const priorityLabels: Record<string, string> = { low: "低", normal: "通常", high: "高" };
const explain = (error: unknown) => error instanceof Error ? error.message : "通信に失敗しました";

function RequiredInput({ field }: { field: Field }) {
  if (field.type === "Checkbox") {
    return <label>{field.name}<select name={field.id} defaultValue="" required>
      <option value="" disabled>選択してください</option><option value="true">はい</option><option value="false">いいえ</option>
    </select></label>;
  }
  if (field.type === "Select" || field.type === "MultiSelect") {
    const multiple = field.type === "MultiSelect";
    return <label>{field.name}<select name={field.id} multiple={multiple} defaultValue={multiple ? [] : ""} required>
      {!multiple && <option value="" disabled>選択してください</option>}
      {field.options.map(option => <option key={option.key} value={option.key}>{option.label}</option>)}
    </select></label>;
  }
  const type = { Text: "text", Number: "number", URL: "url", Date: "date" }[field.type];
  return <label>{field.name}<input required name={field.id} type={type} step={type === "number" ? "any" : undefined} /></label>;
}

export function TaskList({ workspace, token, userId }: Props) {
  const base = `/workspaces/${workspace.id}`;
  const work = { base, token, timezone: workspace.timezone };
  const writable = workspace.role !== "viewer";
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  // Completed tasks pile up (hundreds after a migration), so lists start with open tasks only.
  const [completion, setCompletion] = useState("false");
  const params = useSearchParams();
  const [view, setView] = useState<View>(params.get("view") === "dashboard" ? "dashboard" : "list");
  const dashboard = view === "dashboard";
  const board = view === "board";
  const [showCreate, setShowCreate] = useState(false);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [settingsError, setSettingsError] = useState("");
  const [settingsRevision, setSettingsRevision] = useState(0);
  const [archived, setArchived] = useState(false);
  const [cursors, setCursors] = useState<string[]>([]);
  const cursor = cursors.at(-1);
  const [next, setNext] = useState<string | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [fields, setFields] = useState<Field[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [edit, setEdit] = useState<Task | null>(null);
  const [latest, setLatest] = useState<Task | null>(null);
  const draft = useRef<{ input: string; key: string } | null>(null);
  const pendingActions = useRef(new Map<string, string>());
  const createTitle = useRef<HTMLInputElement>(null);

  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState("");
  const [projectError, setProjectError] = useState("");
  const [projectRevision, setProjectRevision] = useState(0);
  const projectDraft = useRef<{ name: string; key: string } | null>(null);
  const selected = projects.find(item => item.id === project);
  const names = new Map(projects.map(item => [item.id, item.name]));
  const options = projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>);

  useEffect(() => {
    if (dashboard) return;
    const controller = new AbortController();
    async function loadProjects() {
      const auth = await token();
      const all: Project[] = [];
      let cursor: string | null = null;
      do {
        const params = new URLSearchParams({ limit: "100" });
        if (cursor) params.set("cursor", cursor);
        const result = await envelope<Project[]>(auth, `${base}/projects?${params}`, { signal: controller.signal });
        all.push(...result.data);
        cursor = result.next_cursor ?? null;
      } while (cursor);
      if (!controller.signal.aborted) {
        setProjects(all);
        setProjectError("");
      }
    }
    loadProjects().catch(err => { if (!controller.signal.aborted) setProjectError(explain(err)); });
    return () => controller.abort();
  }, [base, token, dashboard, projectRevision]);

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || edit) return;
    const form = event.currentTarget;
    const name = String(new FormData(form).get("name")).trim();
    if (projectDraft.current?.name !== name) projectDraft.current = { name, key: crypto.randomUUID() };
    setSaving(true); setError(""); setMessage("");
    try {
      const operation = await request<{ result_refs: { project_id: string } }>(await token(), `${base}/projects`, {
        method: "POST", body: JSON.stringify({ name }), headers: { "Idempotency-Key": projectDraft.current.key },
      });
      const result = await request<Project>(await token(), base + "/projects/" + operation.result_refs.project_id);
      projectDraft.current = null;
      form.reset();
      setProjects(items => [...items.filter(item => item.id !== result.id), result]);
      setProject(result.id); setArchived(false); setCursors([]);
      setMessage("プロジェクトを作成し、表示対象にしました。");
    } catch (err) { setError(explain(err)); }
    finally { setSaving(false); }
  }

  useEffect(() => {
    if (dashboard) return;
    const controller = new AbortController();
    setSettingsError("");
    token().then(bearer => request<Settings>(bearer, `${base}/settings`, { signal: controller.signal }))
      .then(data => { if (!controller.signal.aborted) setSettings(data); })
      .catch(err => { if (!controller.signal.aborted) setSettingsError(explain(err)); });
    return () => controller.abort();
  }, [base, token, settingsRevision, dashboard]);

  useEffect(() => {
    if (dashboard) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    const params = new URLSearchParams({ q: query, archived: String(archived), limit: board ? "100" : "25" });
    if (project) params.set("project_id", project);
    if (completion && !(board && completion === "false")) params.set("completed", completion);
    if (cursor) params.set("cursor", cursor);
    setLoading(true);
    setError("");
    setTasks([]);
    setNext(null);
    async function loadTasks() {
      const bearer = await token();
      const all = new Map<string, Task>();
      let after: string | null = null;
      do {
        if (after) params.set("cursor", after);
        const page = await envelope<Task[]>(bearer, `${base}/tasks?${params}`, options);
        if (controller.signal.aborted) return;
        for (const task of page.data) all.set(task.id, task);
        after = page.next_cursor ?? null;
      } while (board && after);
      setTasks([...all.values()].filter(task => shown(task, completion, board)));
      setNext(after);
    }
    loadTasks().catch(err => { if (!controller.signal.aborted) setError(explain(err)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [base, token, query, archived, completion, project, cursor, revision, board, dashboard]);

  const [fieldError, setFieldError] = useState("");
  const [fieldRevision, setFieldRevision] = useState(0);
  useEffect(() => {
    if (!writable || dashboard) return;
    const controller = new AbortController();
    async function load() {
      setFieldError("");
      const bearer = await token();
      const all: Field[] = [];
      let after: string | null = null;
      do {
        const params = new URLSearchParams({ limit: "100" });
        if (after) params.set("cursor", after);
        const result = await envelope<Field[]>(bearer, `${base}/custom-fields?${params}`, { signal: controller.signal });
        all.push(...result.data.filter(field => field.required));
        after = result.next_cursor ?? null;
      } while (after);
      if (!controller.signal.aborted) setFields(all);
    }
    load().catch(err => { if (!controller.signal.aborted) setFieldError(explain(err)); });
    return () => controller.abort();
  }, [base, token, writable, fieldRevision, dashboard]);

  function reload() {
    setCursors([]);
    setRevision(value => value + 1);
  }

  function refreshDashboard() {
    setError("");
    setMessage("");
    reload();
  }

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!fields || saving) return;
    const form = event.currentTarget;
    const input = new FormData(form);
    const custom: Record<string, unknown> = {};
    for (const field of fields) {
      const raw = input.get(field.id);
      if (field.type === "MultiSelect") custom[field.id] = input.getAll(field.id);
      else if (field.type === "Number") custom[field.id] = Number(raw);
      else if (field.type === "Checkbox") custom[field.id] = raw === "true";
      else custom[field.id] = raw;
    }
    const body = JSON.stringify({ project_id: project || null, title: input.get("title"), due_date: input.get("due_date") || null, custom_values: custom });
    if (draft.current?.input !== body) draft.current = { input: body, key: crypto.randomUUID() };
    setSaving(true); setError(""); setMessage("");
    try {
      await request(await token(), `${base}/tasks`, {
        method: "POST", body, headers: { "Idempotency-Key": draft.current.key },
      });
      form.reset(); draft.current = null;
      setMessage("タスクを作成しました。"); setSearch(""); setQuery(""); setCompletion("false"); setArchived(false); reload();
      if (board) setShowCreate(false);
      else createTitle.current?.focus();
    } catch (err) { setError(explain(err)); }
    finally { setSaving(false); }
  }

  async function toggleCompletion(task: Task) {
    if (saving) return;
    const action = task.completed_at ? "reopen" : "complete";
    const key = pendingActions.current.get(task.etag) ?? crypto.randomUUID();
    pendingActions.current.set(task.etag, key);
    setSaving(true); setError(""); setMessage("");
    try {
      await request(await token(), `${base}/tasks/${task.id}/${action}`, {
        method: "POST", headers: { "If-Match": task.etag, "Idempotency-Key": key },
      });
      pendingActions.current.delete(task.etag);
      setMessage(task.completed_at ? "タスクを未完了に戻しました。" : completion === "false" ? "タスクを完了しました。完了済みは絞り込みで表示できます。" : "タスクを完了しました。");
      if (completion && cursor && tasks.length === 1 && !next) setCursors(values => values.slice(0, -1));
      setRevision(value => value + 1);
    } catch (err) { setError(explain(err)); }
    finally { setSaving(false); }
  }

  function switchView(value: View) {
    if (value === view) return;
    if (dashboard || value === "dashboard") {
      const url = new URL(window.location.href);
      if (value === "dashboard") url.searchParams.set("view", "dashboard");
      else url.searchParams.delete("view");
      window.history.replaceState(null, "", url);
    }
    setView(value);
    setError("");
    setArchived(false);
    setCursors([]);
    setLoading(true);
    setMessage("");
    setShowCreate(false);
  }

  async function moveTask(task: Task, status: string): Promise<boolean> {
    if (!writable || saving || archived || loading) return false;
    setSaving(true); setError(""); setMessage("");
    try {
      const saved = await request<Task>(await token(), `${base}/tasks/${task.id}`, {
        method: "PATCH", body: JSON.stringify({ status_key: status }), headers: { "If-Match": task.etag },
      });
      setTasks(current => current.map(item => item.id === task.id ? saved : item)
        .filter(item => shown(item, completion, board)));
      const label = settings?.statuses.find(option => option.key === status)?.label ?? status;
      setMessage(`「${saved.title}」を「${label}」に移動しました。`);
      return true;
    } catch (err) {
      setError(explain(err));
      return false;
    } finally { setSaving(false); }
  }

  async function update(task: Task, changes: Partial<Task>, editing: boolean) {
    setSaving(true); setError(""); setMessage("");
    try {
      const bearer = await token();
      await request(bearer, `${base}/tasks/${task.id}`, {
        method: "PATCH", body: JSON.stringify(changes), headers: { "If-Match": task.etag },
      });
      setEdit(null); setLatest(null); setMessage("タスクを更新しました。"); reload();
    } catch (err) {
      setError(explain(err));
      if (editing) {
        try {
          const current = await request<Task>(await token(), `${base}/tasks/${task.id}`);
          if (current.etag !== task.etag) setLatest(current);
        } catch { /* The original error remains visible and the draft stays editable. */ }
      }
    } finally { setSaving(false); }
  }

  return <section className="task-page">
    <p className="workspace-name">{workspace.name}</p>
    <div className="task-heading">
      <h1>{dashboard ? "ダッシュボード" : board ? "カンバン" : "タスク一覧"}</h1>
      <div className="view-switch" role="group" aria-label="タスクの表示形式">
        <button disabled={saving || !!edit} aria-pressed={dashboard} onClick={() => switchView("dashboard")}>ダッシュボード</button>
        <button disabled={saving} aria-pressed={!board && !dashboard} onClick={() => switchView("list")}>一覧</button>
        <button disabled={saving || !!edit} aria-pressed={board} onClick={() => switchView("board")}>カンバン</button>
      </div>
      {board && writable && <button disabled={saving} aria-expanded={showCreate}
        onClick={() => setShowCreate(!showCreate)}>{showCreate ? "作成欄を閉じる" : "＋ タスクを追加"}</button>}
    </div>
    {!dashboard && settingsError && <div className="notice error" role="alert">設定の取得に失敗しました。{settingsError}{" "}
      <button className="secondary" onClick={() => setSettingsRevision(v => v + 1)}>設定を再取得</button></div>}
    {message && <p className="notice" role="status">{message}</p>}
    {error && <div className="notice error" role="alert">{error}{" "}
      <button className="secondary" onClick={dashboard ? refreshDashboard : reload}>{dashboard ? "再読み込み" : "一覧を再取得"}</button></div>}
    {dashboard && <Dashboard base={base} token={token} saving={saving} writable={writable} revision={revision}
      onComplete={toggleCompletion} onRefresh={refreshDashboard} />}
    <div hidden={board}>
    <Reports {...work} userId={userId} role={workspace.role} writable={writable} />
    {workspace.role === "owner" && !edit && <CsvImport {...work} name={workspace.name} refresh={reload} />}
    <RecurringTasks {...work} writable={writable} projectId={project} refresh={reload} />
    <TimeSummary {...work} projectId={project} />
    {(workspace.role === "owner" || workspace.role === "admin") && <DataRepair {...work} />}
    </div>
    {!dashboard && <section className="panel project-tools" aria-label="プロジェクト管理">
      <label>表示するプロジェクト<select disabled={saving || !!edit} value={project}
        onChange={e => { setProject(e.target.value); setCursors([]); setMessage(""); }}>
        <option value="">すべてのプロジェクト</option>
        {project && !names.has(project) && <option value={project}>取得できないプロジェクト</option>}
        {options}
      </select></label>
      {writable && <form onSubmit={createProject}>
        <label>新規プロジェクト名<input required maxLength={120} name="name" disabled={saving || !!edit} /></label>
        <button disabled={saving || !!edit} className="secondary">プロジェクトを作成</button>
      </form>}
      {projectError && <div role="alert">{projectError} <button onClick={() => setProjectRevision(v => v + 1)}>再取得</button></div>}
    </section>}
    {selected && <div hidden={dashboard}>
      <ProjectDetails key={selected.id} project={selected} token={token} base={base} saving={saving}
        setSaving={setSaving} writable={writable} onSave={result => setProjects(items =>
          items.map(item => item.id === result.id ? result : item))} />
      <ProjectKnowledge key={"k" + selected.id} {...work} projectId={selected.id} writable={writable}
        projection={selected} onProjected={result => setProjects(items =>
          items.map(item => item.id === result.id ? { ...item, ...result } : item))} />
    </div>}
    <div hidden={dashboard} className={board ? `board-layout${showCreate ? " show-create" : ""}` : "workspace-layout"}>
      <section className={board ? "board-results" : "panel task-results"} aria-label={board ? "タスクボード" : "タスク一覧"}>
        <div className="task-controls">
        <form className="task-search" onSubmit={e => { e.preventDefault(); if (!saving) { setCursors([]); setQuery(search.trim()); setMessage(""); } }}>
          <label>タスクを検索<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="タイトル・説明" /></label>
          <button className="secondary" disabled={saving}>検索</button>
        </form>
        <div className="task-tabs" aria-label="表示対象">
          {!board && [false, true].map(value => <button type="button" key={String(value)} aria-pressed={archived === value}
            onClick={() => { setArchived(value); setCursors([]); setEdit(null); setLatest(null); }}>
            {value ? "アーカイブ済み" : "使用中"}</button>)}
          <select aria-label="完了状態で絞り込み" value={completion} disabled={saving}
            onChange={event => { setCompletion(event.target.value); setCursors([]); setMessage(""); }}>
            <option value="false">{board ? `未完了と直近${RECENT_DONE_DAYS}日の完了` : "未完了"}</option>
            <option value="true">完了済み</option>
            <option value="">すべて</option>
          </select>
        </div>
          {board && <button className="secondary" disabled={loading || saving} onClick={() => {
            setSettingsRevision(v => v + 1); reload();
          }}>再読み込み</button>}
        </div>
        {loading || (board && !settings && !settingsError) ? <p role="status">読み込み中…</p> : !error && !tasks.length && <p>{query ? "検索条件に一致するタスクはありません。" : completion === "false" ? "未完了のタスクはありません。完了済みは右上の絞り込みで表示できます。" : completion ? "完了済みのタスクはありません。" : "タスクはまだありません。"}</p>}
        {board ? (!loading && settings && !settingsError && <Kanban tasks={tasks} settings={settings}
          writable={writable} saving={saving} onMove={moveTask} projectNames={project ? undefined : names} />) : <>
        <ul className="task-rows">{tasks.map(task => <li key={task.id}>
          <h2>{task.title}</h2>
          {task.project_id && <p>{names.get(task.project_id) ?? "プロジェクト名を取得できません"}</p>}
          <p>{task.completed_at ? <span className="task-done">完了 <time dateTime={task.completed_at}>
            {new Date(task.completed_at).toLocaleString("ja-JP", { dateStyle: "short", timeStyle: "short" })}
          </time></span> : settings?.statuses.find(item => item.key === task.status_key)?.label ?? statusLabels[task.status_key] ?? task.status_key} · 優先度 {settings?.priorities.find(item => item.key === task.priority_key)?.label ?? priorityLabels[task.priority_key] ?? task.priority_key}
            {task.due_date && <> · 期限 <time dateTime={task.due_date}>{task.due_date}</time></>}</p>
          <details className="task-detail">
            <summary>タスク詳細</summary>
            <p>{task.description || "説明はありません。"}</p>
            <p>見積もり {task.estimate_minutes == null ? "未設定" : task.estimate_minutes + "分"} · 子タスク {task.child_progress.completed}/{task.child_progress.total}件完了</p>
            {!archived && !task.completed_at && <p>{task.ready ? "着手可能" : "前提タスクの完了待ち"}</p>}
            {writable && !archived && <TimeEntry {...work} task={task.id} />}
          </details>
          {writable && <div className="actions">
            {!archived && <button className={task.completed_at ? "secondary" : undefined}
              disabled={saving || edit?.id === task.id} onClick={() => toggleCompletion(task)}>
              {task.completed_at ? "未完了に戻す" : "完了"}</button>}
            <button className="secondary" disabled={saving} onClick={() => { setEdit(task); setLatest(null); }}>編集</button>
            <button className="secondary" disabled={saving} onClick={() => update(task, { archived_at: archived ? null : new Date().toISOString() }, false)}>
              {archived ? "復元" : "アーカイブ"}</button>
          </div>}
        </li>)}</ul>
        {(cursor || next) && <div className="actions"><button disabled={!cursor || loading} onClick={() => setCursors(c => c.slice(0, -1))}>前へ</button>
          <button disabled={!next || loading} onClick={() => next && setCursors(c => [...c, next])}>次へ</button></div>}
        </>}
      </section>
      {writable && (edit ? <form className="panel create" onSubmit={e => { e.preventDefault(); void update(edit, { title: edit.title, project_id: edit.project_id, parent_id: edit.parent_id, tag_ids: edit.tag_ids, estimate_minutes: edit.estimate_minutes, priority_key: edit.priority_key, description: edit.description, due_date: edit.due_date }, true); }}>
        <h2>タスクを編集</h2>
        <label>タイトル<input autoFocus required maxLength={120} value={edit.title} onChange={e => setEdit({ ...edit, title: e.target.value })} /></label>
        <label>所属プロジェクト<select value={edit.project_id ?? ""} onChange={e => setEdit({ ...edit, project_id: e.target.value || null })}>
          <option value="">未所属</option>
          {edit.project_id && !names.has(edit.project_id) && <option value={edit.project_id}>現在の所属</option>}
          {options}
        </select></label>
        <TaskOptions key={edit.id} base={base} token={token} task={edit} settings={settings}
          change={patch => setEdit(current => current && { ...current, ...patch })} busy={saving} setBusy={setSaving}/>
        <label>説明<textarea maxLength={8000} value={edit.description} onChange={e => setEdit({ ...edit, description: e.target.value })} /></label>
        <label>期限<input type="date" value={edit.due_date ?? ""} onChange={e => setEdit({ ...edit, due_date: e.target.value || null })} /></label>
        {latest && <section aria-label="保存済みの内容"><h2>保存済みの内容</h2><p>{latest.title}<br />{latest.description}<br />所属 {latest.project_id ? names.get(latest.project_id) ?? "不明" : "未所属"}<br />期限 {latest.due_date ?? "なし"}</p>
          <button type="button" className="secondary" onClick={() => { setEdit({ ...edit, etag: latest.etag }); setLatest(null); }}>この版に入力内容を適用する</button></section>}
        <div className="actions"><button disabled={saving || !!latest}>保存</button><button type="button" className="secondary" disabled={saving} onClick={() => { setEdit(null); setLatest(null); }}>キャンセル</button></div>
      </form> : <form className="panel create" onSubmit={create}>
        <h2>タスクを作成</h2><small>作成先 · {project ? names.get(project) ?? "不明" : "未所属"}</small><label>タイトル<input ref={createTitle} name="title" required maxLength={120}/></label>
        <label>期限<input type="date" name="due_date" /></label>
        {fields?.map(field => <RequiredInput key={field.id} field={field} />)}
        {fieldError && <div role="alert">{fieldError} <button type="button" className="secondary" onClick={() => setFieldRevision(v => v + 1)}>項目を再取得</button></div>}
        <button disabled={saving || !fields}>作成</button>
      </form>)}
    </div>
  </section>;
}
